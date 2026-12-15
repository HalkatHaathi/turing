"""Insights: counters about what the Host did, never about what it was told.

Every record is a count of calls and their total time, kept per minute under a few short labels. A label that is
not a plain lowercase word is stored as "other", so a repository name, an email or an error message cannot get in
by accident. Teammates appear only as keyed hashes. Raw minutes are kept 90 days, then added up into days, kept 13 months.
"""
import contextvars
import hashlib
import hmac
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager

RAW_DAYS, DAILY_DAYS = 90, 396
FLUSH_SECONDS = 5  # counts are added up in memory meanwhile; a crash loses at most this much
BUCKETS = (0.1, 0.5, 1, 5, 15, 60, 300, 3600)  # upper bounds in seconds; a slower call goes in the last
_WORD = re.compile(r"[a-z0-9_.:-]{1,48}")
_DIMS = "integration, operation, target, who, outcome, kind, bucket"
_TABLE = f"({{at}} INTEGER NOT NULL, integration TEXT, operation TEXT, target TEXT, who TEXT, outcome TEXT, kind TEXT, " \
         f"bucket REAL, calls INTEGER, seconds REAL, amount REAL, PRIMARY KEY ({{at}}, {_DIMS})) WITHOUT ROWID"


def word(value):
    text = str(value or "").lower()
    return text if _WORD.fullmatch(text) else ("other" if text else "")


class Insights:
    def __init__(self, path=":memory:", secret=None, clock=time.time):
        self.secret, self.clock = secret or os.urandom(32), clock
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.lock, self.pending, self.flushed, self.pruned = threading.Lock(), {}, clock(), 0
        for table, at in (("minute", "at"), ("day", "at")):
            self.db.execute(f"CREATE TABLE IF NOT EXISTS {table} " + _TABLE.format(at=at))

    def person_id(self, login):
        """The label a Teammate has in the counters: the same every time, and not reversible without the secret."""
        return hmac.new(self.secret, login.strip().lower().encode(), hashlib.sha256).hexdigest()[:16]

    def record(self, integration, operation, seconds, outcome="ok", kind="", target="", who=None, amount=0):
        """Count one call. `who` is a login, which is hashed here; `amount` is what the call used, such as tokens."""
        bucket = next((b for b in BUCKETS if seconds <= b), BUCKETS[-1])
        key = (int(self.clock()) // 60 * 60, word(integration), word(operation), word(target),
               self.person_id(who) if who else "", word(outcome), word(kind), bucket)
        with self.lock:
            calls, total, used = self.pending.get(key, (0, 0.0, 0))
            self.pending[key] = (calls + 1, total + seconds, used + amount)
            if self.clock() - self.flushed >= FLUSH_SECONDS:
                self._flush()

    def read(self, since, until=None, integration=None):
        """Rows [{integration, operation, target, who, outcome, kind, bucket, calls, seconds, amount}] between two times."""
        until = self.clock() + 60 if until is None else until
        with self.lock:
            self._flush()
            rows = self.db.execute(
                f"SELECT {_DIMS}, SUM(calls), SUM(seconds), SUM(amount) FROM (SELECT * FROM minute UNION ALL SELECT * FROM day) "
                f"WHERE at >= ? AND at < ? AND (? IS NULL OR integration = ?) GROUP BY {_DIMS}",
                (since, until, integration, integration)).fetchall()
        return [dict(zip(("integration", "operation", "target", "who", "outcome", "kind", "bucket", "calls", "seconds", "amount"), row))
                for row in rows]

    def daily(self, since, until=None):
        """[(day start, integration, operation, target, outcome, kind, calls, seconds, amount)], no Teammate in them."""
        until = self.clock() + 60 if until is None else until
        with self.lock:
            self._flush()
            return self.db.execute(
                "SELECT at / 86400 * 86400 AS day, integration, operation, target, outcome, kind, SUM(calls), SUM(seconds), "
                "SUM(amount) FROM (SELECT * FROM minute UNION ALL SELECT * FROM day) WHERE at >= ? AND at < ? "
                "GROUP BY 1, 2, 3, 4, 5, 6 ORDER BY 1, 2, 3, 4, 5, 6", (since, until)).fetchall()

    def prune(self):
        """Add whole days older than the raw limit up into the daily table; drop days past its limit."""
        with self.lock:
            self._flush()
            self._prune()

    def _flush(self):
        self.flushed = self.clock()
        pending, self.pending = self.pending, {}
        with self.db:
            self.db.executemany(
                f"INSERT INTO minute VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET "
                f"calls = calls + excluded.calls, seconds = seconds + excluded.seconds, amount = amount + excluded.amount",
                [(*key, *counted) for key, counted in pending.items()])
        if self.clock() - self.pruned >= 86400:
            self._prune()

    def _prune(self):
        now = self.clock()
        self.pruned = now
        edge = int(now - RAW_DAYS * 86400) // 86400 * 86400
        with self.db:
            self.db.execute(
                f"INSERT INTO day SELECT at / 86400 * 86400, {_DIMS}, SUM(calls), SUM(seconds), SUM(amount) FROM minute WHERE at < ? "
                f"GROUP BY 1, {_DIMS} ON CONFLICT DO UPDATE SET calls = calls + excluded.calls, "
                f"seconds = seconds + excluded.seconds, amount = amount + excluded.amount", (edge,))
            self.db.execute("DELETE FROM minute WHERE at < ?", (edge,))
            self.db.execute("DELETE FROM day WHERE at < ?", (now - DAILY_DAYS * 86400,))


def open_store(path):
    """The Host's store beside its database, with the secret that hashes Teammates kept in a file only this account reads."""
    key_file = f"{path}.insights-key"
    if not os.path.exists(key_file):
        with open(os.open(key_file, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as file:
            file.write(os.urandom(32))
    with open(key_file, "rb") as file:
        return Insights(f"{path}.insights", file.read())


_store = None


def current():
    return _store


def use(store):
    """Make this the store every record goes to; None turns recording off (the default)."""
    global _store
    _store = store


# who and which Task the work in this thread is for, and the Failure log to tell when a timed call fails
at_work = contextvars.ContextVar("at_work", default=(None, None))
failed = None
CHECKING = "\0check"


@contextmanager
def working_for(login, task_id):
    token = at_work.set((login, task_id))
    try:
        yield
    finally:
        at_work.reset(token)


def fail(integration, operation, kind, error, who=None, task_id=None):
    """Tell the Failure log about a failure, if there is one. It must never break what it is told about."""
    if failed:
        login, at = at_work.get()
        if login == CHECKING:  # the model check failing is not itself a failure to look into
            return
        try:
            failed(integration, operation, kind, str(error), who or login, task_id or at)
        except Exception:
            pass


def record(*args, **kwargs):
    if _store:
        _store.record(*args, **kwargs)


def kind_of(error):
    """What went wrong, as a label: an HTTP status, a status a class carries, or the class's own name."""
    for name in ("code", "status"):
        value = getattr(error, name, None)
        if isinstance(value, int):
            return f"http_{value}"
        if isinstance(value, str) and value:
            return value
    return type(error).__name__


@contextmanager
def timed(integration, operation, target="", who=None):
    """Count the call inside the block, as ok or as an error of some kind; the error goes on."""
    start = time.monotonic()
    try:
        yield
    except BaseException as error:
        record(integration, operation, time.monotonic() - start, "error", kind_of(error), target, who)
        if isinstance(error, Exception) and integration not in ("slack", "model", "task", "signin"):
            fail(integration, operation, kind_of(error), error, who)
        raise
    record(integration, operation, time.monotonic() - start, "ok", "", target, who)
