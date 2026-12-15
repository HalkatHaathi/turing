import json
import sqlite3
import time
import zlib
from contextlib import closing

from . import insights

# the kinds of event that are also counted in the Insights, for the alerts that look at how often they happen
COUNTED = {"interrupted", "pr_failed", "base_moved", "approval_requested", "approval"}


class EventLog:
    """Append-only record of everything that happened in each Task."""

    def __init__(self, path, output_days=30, output_task_bytes=50_000_000, output_host_bytes=1_000_000_000):
        """The limits are on saved outputs: their age, and their size once compressed."""
        self.path = str(path)
        self.output_days = output_days
        self.output_task_bytes, self.output_host_bytes = output_task_bytes, output_host_bytes
        self._execute("CREATE TABLE IF NOT EXISTS events "
                      "(seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL, event TEXT NOT NULL)")
        if "at" not in [row[1] for row in self._execute("PRAGMA table_info(events)")]:
            self._execute("ALTER TABLE events ADD COLUMN at REAL")  # logs from before this have no times
        # whole outputs the model was shown only the start of; apart, as the log is read at every step
        self._execute("CREATE INDEX IF NOT EXISTS events_by_task ON events (task_id)")
        self._execute("CREATE INDEX IF NOT EXISTS events_by_time ON events (at)")
        # the pull requests no one has merged or closed yet, so that finding them is not a read of every Task
        self._execute("CREATE TABLE IF NOT EXISTS open_prs (task_id TEXT NOT NULL, repo TEXT NOT NULL, branch TEXT NOT NULL, "
                      "since REAL NOT NULL, checked REAL NOT NULL, PRIMARY KEY (task_id, repo))")
        # AUTOINCREMENT: the number of a removed output must never come to mean another one
        self._execute("CREATE TABLE IF NOT EXISTS outputs "
                      "(ref INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, data BLOB NOT NULL)")

    def append(self, task_id, type, **data):
        self._execute("INSERT INTO events (task_id, event, at) VALUES (?, ?, ?)",
                      (task_id, json.dumps({"type": type, **data}), time.time()))
        if type in COUNTED:
            insights.record("event", type, 0, ("allowed" if data.get("allow") else "rejected") if type == "approval" else "ok")

    def watch(self, task_id, repo, branch):
        """Start asking about this pull request; one already watched for the same branch is left as it is."""
        self._execute("DELETE FROM open_prs WHERE task_id = ? AND repo = ? AND branch != ?", (task_id, repo, branch))
        self._execute("INSERT OR IGNORE INTO open_prs VALUES (?, ?, ?, ?, 0)", (task_id, repo, branch, time.time()))

    def watched(self):
        """[(task_id, repo, branch, since, checked)]: the pull requests still open, as far as is known."""
        return self._execute("SELECT task_id, repo, branch, since, checked FROM open_prs")

    def checked(self, task_id, repo, now):
        self._execute("UPDATE open_prs SET checked = ? WHERE task_id = ? AND repo = ?", (now, task_id, repo))

    def unwatch(self, task_id, repo):
        self._execute("DELETE FROM open_prs WHERE task_id = ? AND repo = ?", (task_id, repo))

    def read(self, task_id):
        rows = self._execute("SELECT event FROM events WHERE task_id = ? ORDER BY seq", (task_id,))
        return [json.loads(row[0]) for row in rows]

    def save_output(self, task_id, text):
        """Keep a Task's long output; return the number it is fetched by."""
        # bytes that are not text arrive as lone surrogates, which cannot be encoded
        data = zlib.compress(text.encode("utf-8", "replace"))
        with closing(sqlite3.connect(self.path)) as db, db:
            ref = db.execute("INSERT INTO outputs (task_id, data) VALUES (?, ?)", (task_id, data)).lastrowid
        self.prune_outputs()
        return ref

    def output(self, task_id, ref):
        """That output, or None: a Task is given only its own."""
        rows = self._execute("SELECT data FROM outputs WHERE ref = ? AND task_id = ?", (ref, task_id))
        return zlib.decompress(rows[0][0]).decode() if rows else None

    def prune_outputs(self, now=None):
        """Remove the outputs of Tasks left alone too long, then the oldest beyond either size limit."""
        before = (time.time() if now is None else now) - self.output_days * 86400
        self._execute("DELETE FROM outputs WHERE task_id IN (SELECT task_id FROM events WHERE task_id IN "
                      "(SELECT task_id FROM outputs) GROUP BY task_id HAVING MAX(at) < ?)", (before,))
        # newest first, adding up: whatever lies past the limit goes
        for group, limit in (("PARTITION BY task_id", self.output_task_bytes), ("", self.output_host_bytes)):
            self._execute("DELETE FROM outputs WHERE ref IN (SELECT ref FROM (SELECT ref, SUM(length(data)) "
                          f"OVER ({group} ORDER BY ref DESC) AS total FROM outputs) WHERE total > ?)", (limit,))

    def delete(self, task_id):
        self._execute("DELETE FROM events WHERE task_id = ?", (task_id,))
        self._execute("DELETE FROM open_prs WHERE task_id = ?", (task_id,))
        self._execute("DELETE FROM outputs WHERE task_id = ?", (task_id,))

    def recent(self, since):
        """The Tasks that have had an event since then."""
        return [row[0] for row in self._execute("SELECT DISTINCT task_id FROM events WHERE at >= ?", (since,))]

    def last_time(self, task_id, type):
        """When the Task's latest event of this type was recorded, or None."""
        row = self._execute("SELECT MAX(at) FROM events WHERE task_id = ? AND event LIKE ?", (task_id, f'{{"type": "{type}"%'))
        return row[0][0]

    def stored_bytes(self):
        """What the saved outputs take now, compressed."""
        return self._execute("SELECT COALESCE(SUM(length(data)), 0) FROM outputs")[0][0]

    def span(self, task_id):
        """(when the Task's first event, and its latest, were recorded); zeros for a log from before times."""
        first, last = self._execute("SELECT MIN(at), MAX(at) FROM events WHERE task_id = ?", (task_id,))[0]
        return first or 0, last or 0

    def tasks(self):
        return [row[0] for row in self._execute("SELECT task_id FROM events GROUP BY task_id ORDER BY MIN(seq)")]

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
