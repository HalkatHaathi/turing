"""Alert rules: a measure of the Host must not cross a level for a set time, or someone is told on Slack.

Every rule is in `RULES`: what it measures, which way is bad, the level and window it starts with and how many samples it
needs before it says anything. The Admin may change a rule's level and window or switch it off; an Owner may switch on the
rules about their own Tasks. The rules are checked once a minute from the counters in the Insights store. A rule fires
after two bad checks in a row, says once when it recovers, and after firing keeps quiet for an hour unless things are
worse than when it spoke. A Slack message holds only a kind, numbers and a link.
"""
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import closing

from cryptography.fernet import Fernet, InvalidToken

from . import host_insights, insights
from .providers import _master

MUTE = 3600
CHECKS = 2  # bad checks in a row before it speaks
WORSE = 1.5  # how much further past the level than when it last spoke counts as worse
HOOK = re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9]+/[A-Za-z0-9]+/[A-Za-z0-9]+")

# audience: admin (the Host's own webhook) or owner (each person's own); kind: level (a measure) or event (a thing that happened)
RULES = {
    "integration_success": dict(audience="admin", label="Success rate of an integration is low", comparison="lt", level=0.95, window=900, min=5, unit="percent"),
    "integration_down": dict(audience="admin", label="An integration has had no success (successes in the window)", comparison="lt", level=1, window=300, min=3, unit="count"),
    "provider_errors": dict(audience="admin", label="Provider error rate is high", comparison="gt", level=0.10, window=900, min=10, unit="percent"),
    "provider_slow": dict(audience="admin", label="Provider replies are slow (p95 bucket, seconds)", comparison="gt", level=60, window=900, min=10, unit="seconds"),
    "sandbox_failures": dict(audience="admin", label="Sandboxes fail to start", comparison="gt", level=0.05, window=3600, min=10, unit="percent"),
    "sandbox_slow": dict(audience="admin", label="Sandboxes start slowly (p95 bucket, seconds)", comparison="gt", level=90, window=3600, min=10, unit="seconds"),
    "cache_low": dict(audience="admin", label="Prompt cache hit rate is low", comparison="lt", level=0.30, window=3600, min=100_000, unit="percent"),
    "queue_full": dict(audience="admin", label="Every Task slot has been busy", comparison="gt", level=600, window=0, min=1, unit="seconds"),
    "interrupted": dict(audience="admin", label="Tasks were interrupted and recovered", comparison="gt", level=0, window=3600, min=1, unit="count"),
    "delivery_failures": dict(audience="admin", label="Pull requests fail or the base moved", comparison="gt", level=0.20, window=86400, min=5, unit="percent"),
    "merge_rate": dict(audience="admin", label="Few pull requests are merged as the agent wrote them", comparison="lt", level=0.40, window=7 * 86400, min=10, unit="percent"),
    "risky_rejected": dict(audience="admin", label="Risky commands are mostly rejected", comparison="gt", level=0.50, window=86400, min=5, unit="percent"),
    "signin_failures": dict(audience="admin", label="Sign-in failures", comparison="gt", level=5, window=600, min=1, unit="count"),
    "storage_full": dict(audience="admin", label="Saved outputs fill the Host's limit", comparison="gt", level=0.80, window=0, min=1, unit="percent"),
    "prices_stale": dict(audience="admin", label="The price list is old (days)", comparison="gt", level=14, window=0, min=1, unit="count"),
    "daily_spend": dict(audience="admin", label="Spend in a day is over budget (dollars)", comparison="gt", level=None, window=86400, min=1, unit="dollars"),
    "approval_waiting": dict(audience="owner", label="A risky command has waited for you", comparison="gt", level=600, window=0, min=1, unit="seconds"),
    "task_cost": dict(audience="owner", label="A Task costs more than (dollars)", comparison="gt", level=5.0, window=0, min=1, unit="dollars"),
    "task_steps": dict(audience="owner", label="A Task has taken more steps than", comparison="gt", level=200, window=0, min=1, unit="count"),
    "task_compactions": dict(audience="owner", label="A Task has summarised its context more times than", comparison="gt", level=5, window=0, min=1, unit="count"),
    # said the moment they happen, not on the check: `instant` rules have a level that is compared at that moment
    "sandbox_failed": dict(audience="owner", kind="event", label="A Sandbox could not start for your Task"),
    "sandbox_lost": dict(audience="owner", kind="event", label="Your Task's Sandbox was lost (the Host or Sandbox stopped) and the Task is being resumed"),
    "task_sandbox_slow": dict(audience="owner", instant=True, label="A Sandbox took longer than this to start (seconds)", comparison="gt", level=120, window=0, min=1, unit="seconds"),
    "task_finished": dict(audience="owner", kind="event", label="A Task finished or failed"),
    "pr_ended": dict(audience="owner", kind="event", label="A pull request was merged or closed"),
}
OWN = host_insights.OWN | {"slack"}  # what is not an outside thing to depend on (and Slack failing cannot be told by Slack)


class _NoPeople:
    @staticmethod
    def logins():
        return []


def post(hook, text):
    """Send one message to a Slack incoming webhook; raises with a short reason if it was not taken."""
    if not HOOK.fullmatch(hook):
        raise ValueError("that is not a Slack incoming webhook address (https://hooks.slack.com/services/...)")
    request = urllib.request.Request(hook, json.dumps({"text": text}).encode(), {"Content-Type": "application/json"})
    with insights.timed("slack", "post"):
        try:
            with urllib.request.build_opener(_NoRedirect).open(request, timeout=10) as response:
                response.read(200)
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"Slack answered {error.code}") from None
        except OSError:
            raise RuntimeError("Slack could not be reached") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _bad(value, level, comparison):
    return value < level if comparison == "lt" else value > level


def _worse(value, then, level, comparison):
    """Past the level by clearly more than when it last spoke."""
    return abs(value - level) >= WORSE * max(abs(then - level), 1e-9)


def show(value, unit):
    if value is None:
        return "–"
    if unit == "percent":
        return f"{value * 100:.0f}%"
    if unit == "seconds":
        return f"{value / 60:.0f} min" if value >= 120 else f"{value:.0f} s"
    if unit == "dollars":
        return f"${value:.2f}"
    return f"{value:g}"


class Alerts:
    def __init__(self, db_path, store=None, prices=None, admin_hook=None, public_url="", clock=time.time, send=post,
                 interval=60, sync=False, probe=None):
        self.path, self.prices, self.clock, self.send, self.interval = f"{db_path}.alerts", prices, clock, send, interval
        self.store = store
        self.admin_hook, self.public_url, self.sync, self.probe = admin_hook, public_url.rstrip("/"), sync, probe
        self.last, self.saturated, self.lock = 0.0, None, threading.Lock()
        self._fernet = Fernet(_master(str(db_path)))
        self.failures = None  # the Failure log: its latest reason goes into the Admin's alerts
        self.people = None  # set by the Host: needed to count Teammates in the digest
        for sql in ("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)",
                    "CREATE TABLE IF NOT EXISTS rules (rule TEXT PRIMARY KEY, enabled INTEGER, level REAL, window REAL)",
                    "CREATE TABLE IF NOT EXISTS owner_rules (owner TEXT NOT NULL, rule TEXT NOT NULL, enabled INTEGER NOT NULL, "
                    "level REAL, PRIMARY KEY (owner, rule))",
                    "CREATE TABLE IF NOT EXISTS hooks (owner TEXT PRIMARY KEY, hook BLOB NOT NULL)",
                    "CREATE TABLE IF NOT EXISTS state (rule TEXT NOT NULL, subject TEXT NOT NULL, owner TEXT NOT NULL DEFAULT '', "
                    "bad INTEGER NOT NULL, firing INTEGER NOT NULL, silent INTEGER NOT NULL, value REAL, muted_until REAL NOT NULL, "
                    "PRIMARY KEY (rule, subject, owner))"):
            self._execute(sql)

    # --- what a person may set
    def rules(self, owner=None):
        """The rules this audience may see, as they stand: [{id, label, level, window, enabled, ...}]. `owner` None is the
        Admin's view of the Host's rules; a login is that person's view of the rules about their own Tasks."""
        out = []
        for rule_id, base in RULES.items():
            if (base["audience"] == "admin") != (owner is None):
                continue
            if owner is None:
                row = self._execute("SELECT enabled, level, window FROM rules WHERE rule = ?", (rule_id,))
                enabled, level, window = row[0] if row else (None, None, None)
                level = base["level"] if level is None else level
                window = window or base.get("window")
                on = level is not None and (True if enabled is None else bool(enabled))  # no budget set: nothing to cross
            else:
                row = self._execute("SELECT enabled, level FROM owner_rules WHERE owner = ? AND rule = ?", (owner, rule_id))
                on = bool(row and row[0][0])
                level = row[0][1] if row and row[0][1] is not None else base.get("level")
                window = None
            out.append({"id": rule_id, **{k: v for k, v in base.items() if k not in ("level", "window")}, "level": level,
                        "window": window, "enabled": on, "kind": base.get("kind", "level")})
        return out

    def set_rule(self, rule_id, owner=None, enabled=None, level=None, window=None):
        """Change a rule: the Admin's (owner None) level, window and switch, or a person's switch and level."""
        base = RULES.get(rule_id)
        if not base or (base["audience"] == "admin") != (owner is None):
            raise ValueError("there is no such rule")
        if level is not None and (type(level) not in (int, float) or not 0 <= level <= 1e9 or base.get("kind") == "event"):
            raise ValueError("give a level as a number")
        if window is not None and (type(window) not in (int, float) or not 60 <= window <= 30 * 86400 or not base.get("window")):
            raise ValueError("give a window between a minute and 30 days")
        if owner is None:
            cur = next(r for r in self.rules() if r["id"] == rule_id)
            row = self._execute("SELECT enabled FROM rules WHERE rule = ?", (rule_id,))
            kept = row[0][0] if row else None  # never switched by hand: left to its default
            self._execute("INSERT OR REPLACE INTO rules VALUES (?, ?, ?, ?)", (
                rule_id, kept if enabled is None else int(enabled), cur["level"] if level is None else level,
                cur["window"] if window is None else window))
        else:
            cur = next(r for r in self.rules(owner) if r["id"] == rule_id)
            self._execute("INSERT OR REPLACE INTO owner_rules VALUES (?, ?, ?, ?)", (
                owner, rule_id, int(cur["enabled"] if enabled is None else enabled), cur["level"] if level is None else level))
        self._execute("DELETE FROM state WHERE rule = ? AND owner = ?", (rule_id, owner or ""))  # judged afresh

    def set_hook(self, owner, hook):
        """Keep this person's Slack webhook, encrypted; an empty one removes it."""
        hook = (hook or "").strip()
        if not hook:
            return self._execute("DELETE FROM hooks WHERE owner = ?", (owner,))
        if not HOOK.fullmatch(hook):
            raise ValueError("that is not a Slack incoming webhook address (https://hooks.slack.com/services/...)")
        self._execute("INSERT OR REPLACE INTO hooks VALUES (?, ?)", (owner, self._fernet.encrypt(hook.encode())))

    def has_hook(self, owner):
        return bool(self._execute("SELECT 1 FROM hooks WHERE owner = ?", (owner,)))

    def _hook(self, owner):
        if owner is None or owner == "":
            return self.admin_hook
        row = self._execute("SELECT hook FROM hooks WHERE owner = ?", (owner,))
        try:
            return self._fernet.decrypt(row[0][0]).decode() if row else None
        except InvalidToken:
            return None

    def test(self, owner=None):
        """Send a test message to this person's webhook, or the Host's. Raises why it did not go."""
        hook = self._hook(owner)
        if not hook:
            raise ValueError("no Slack webhook is set")
        self.send(hook, f"Test alert: Slack is connected. {self._link('')}".strip())

    # --- events about a person's own Tasks
    def notify(self, rule_id, owner, task_id, detail, value=None, mute=0):
        """Tell this person a thing happened to their Task, if they asked to hear of it. `value` is compared with their
        level for a rule that has one; `mute` keeps the same thing for the same Task quiet for that many seconds."""
        row = self._execute("SELECT level FROM owner_rules WHERE owner = ? AND rule = ? AND enabled = 1", (owner or "", rule_id))
        if not owner or not row:
            return
        base = RULES[rule_id]
        if value is not None:
            level = base["level"] if row[0][0] is None else row[0][0]
            if not _bad(value, level, base["comparison"]):
                return
        hook = self._hook(owner)
        if not hook:
            return
        now = self.clock()
        if mute:
            quiet = self._execute("SELECT muted_until FROM state WHERE rule = ? AND subject = ? AND owner = ?", (rule_id, task_id, owner))
            if quiet and quiet[0][0] > now:
                return
            self._execute("INSERT OR REPLACE INTO state VALUES (?, ?, ?, 0, 0, 0, NULL, ?)", (rule_id, task_id, owner, now + mute))
        text = f"{RULES[rule_id]['label']}: {insights.word(detail).replace('_', ' ')} · {self._link(f'/tasks/{insights.word(task_id)}')}"
        self._deliver(hook, text)

    # --- the check
    def tick(self):
        """Check the rules if it is time. Called often; does something once an interval."""
        now = self.clock()
        if now - self.last >= self.interval:
            self.last = now
            self.evaluate(now)
            self.weekly(now)

    def weekly(self, now):
        """On Monday from 8 in the morning, send last week's digest to the Admin, once. Without a webhook, nothing."""
        when = time.localtime(now)
        day = time.strftime("%Y-%m-%d", when)
        if not self.admin_hook or not self.store or when.tm_wday != 0 or when.tm_hour < 8:
            return
        if self._execute("SELECT 1 FROM meta WHERE key = 'digest' AND value = ?", (day,)):
            return
        try:
            self.send(self.admin_hook, self.digest(now))
        except Exception:  # counted under `slack`; asked again on the next check
            return
        self._execute("INSERT OR REPLACE INTO meta VALUES ('digest', ?)", (day,))

    def digest(self, now):
        """The week in a few lines: counts and names of integrations only."""
        s = host_insights.summary(self.store, self.people or _NoPeople(), self.prices, now, 7)
        done, pr, cost = s["tasks"]["finished"], s["tasks"]["pull_requests"], s["cost"]
        tasks = sum(done.values())
        lines = [f"Weekly digest · {tasks} Tasks finished · {s['teammates']['active']} of {s['teammates']['total']} Teammates active"]
        if pr:
            lines.append("Pull requests: " + ", ".join(f"{n} {k.replace('_', ' ')}" for k, n in sorted(pr.items())))
        if cost["usd"] is not None:
            lines.append(f"Estimated spend ${cost['usd']:.2f}" + (f" · ${cost['usd'] / tasks:.2f} per Task" if tasks else "")
                         + (f" · ${cost['per_merged_pr']:.2f} per merged pull request" if cost["per_merged_pr"] else ""))
        else:
            lines.append("Estimated spend: no price known for the models used")
        worst = max((i for i in s["integrations"] if i["errors"]), key=lambda i: i["errors"], default=None)
        lines.append(f"Most failing integration: {insights.word(worst['name'])} ({worst['errors']} of {worst['calls']} calls)" if worst
                     else "No integration had a failure")
        return "\n".join(lines) + (f"\n{self._link('/host')}" if self.public_url else "")

    def evaluate(self, now):
        probe = self.probe(now) if self.probe else {}
        if self.prices:
            self.prices.refresh_due()
        active = {r["id"]: r for r in self.rules() if r["enabled"]}
        for rule_id, rule in active.items():
            seen = set()
            for subject, value, sample in self._measure(rule_id, rule, now, probe):
                seen.add(subject)
                self._step(rule_id, rule, "", subject, value, sample, now)
            self._forget(rule_id, "", seen, rule, now)
        for owner, owned in self._owners().items():
            tasks = [t for t in probe.get("tasks", []) if t["owner"] == owner]
            for rule_id, rule in owned.items():
                seen = set()
                for task in tasks:
                    value = {"approval_waiting": task.get("approval_wait"), "task_cost": task.get("usd"),
                             "task_steps": task.get("steps"), "task_compactions": task.get("compactions")}[rule_id]
                    if value is not None:
                        seen.add(task["id"])
                        self._step(rule_id, rule, owner, task["id"], value, 1, now)
                self._forget(rule_id, owner, seen, rule, now)

    def _owners(self):
        out = {}
        for owner, rule_id in self._execute("SELECT owner, rule FROM owner_rules WHERE enabled = 1"):
            base = RULES.get(rule_id)
            if base and base.get("kind", "level") == "level" and not base.get("instant"):
                level = self._execute("SELECT level FROM owner_rules WHERE owner = ? AND rule = ?", (owner, rule_id))[0][0]
                out.setdefault(owner, {})[rule_id] = {**base, "level": base["level"] if level is None else level, "id": rule_id}
        return out

    def _forget(self, rule_id, owner, seen, rule, now):
        """What was measured before and is not now (a Task that ended) counts as back to normal."""
        for (subject,) in self._execute("SELECT subject FROM state WHERE rule = ? AND owner = ?", (rule_id, owner)):
            if subject not in seen:
                self._step(rule_id, rule, owner, subject, None, 0, now)

    def _step(self, rule_id, rule, owner, subject, value, sample, now):
        bad = value is not None and sample >= rule["min"] and _bad(value, rule["level"], rule["comparison"])
        row = self._execute("SELECT bad, firing, silent, value, muted_until FROM state WHERE rule = ? AND subject = ? AND owner = ?",
                            (rule_id, subject, owner))
        count, firing, silent, then, muted = row[0] if row else (0, 0, 0, None, 0)
        send = None
        if bad:
            count += 1
            if count >= CHECKS and not firing:
                firing = 1
                silent = int(now < muted and not _worse(value, then, rule["level"], rule["comparison"]))
                if not silent:
                    send, then, muted = "fire", value, now + MUTE
            elif firing and not silent and _worse(value, then, rule["level"], rule["comparison"]):
                send, then = "worse", value
        else:
            count = 0
            if firing:
                firing = 0
                send = None if silent else "recovered"
                silent = 0
        if row or bad:
            self._execute("INSERT OR REPLACE INTO state VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                          (rule_id, subject, owner, count, firing, silent, then, muted))
        if send:
            self._tell(rule_id, rule, owner, subject, value, send)

    def _tell(self, rule_id, rule, owner, subject, value, kind):  # shortcut: the reason is the latest of the integration, not of this rule's window
        hook = self._hook(owner)
        if not hook:
            return
        name = {"fire": "ALERT", "worse": "WORSE", "recovered": "RECOVERED"}[kind]
        where = insights.word(subject) if subject not in ("", "all") else ""
        window = f" over {show(rule['window'], 'seconds')}" if rule.get("window") and value is not None else ""
        shown = f"now {show(value, rule['unit'])}, limit {show(rule['level'], rule['unit'])}" if value is not None else "back to normal"
        link = self._link(f"/tasks/{insights.word(subject)}") if owner else self._link("/host")
        why = self._reason(rule_id, subject) if kind != "recovered" and not owner else ""
        self._deliver(hook, f"[{name}] {rule['label']}{' · ' + where if where else ''} · {shown}{window}{why} · {link}")

    def _reason(self, rule_id, subject):
        """The latest checked reason for the integration a rule is about, for the Admin: ' · why: ...'."""
        integration = subject if rule_id.startswith("integration_") else rule_id.split("_")[0]
        mine = [g for g in (self.failures.groups() if self.failures else []) if g["integration"] == integration and g["message"]]
        return f" · why: {mine[0]['message'].replace('<', '(').replace('>', ')').replace('&', '+')}" if mine else ""

    def _link(self, path):
        return f"{self.public_url}/#{path}" if self.public_url else ""

    def _deliver(self, hook, text):
        def go():
            try:
                self.send(hook, text)
            except Exception:  # a message that cannot be sent is counted in the Insights (`slack`), and nothing else is lost
                pass
        go() if self.sync else threading.Thread(target=go, daemon=True).start()

    # --- the measures
    def _measure(self, rule_id, rule, now, probe):
        """[(subject, value, sample)] for one rule."""
        window = rule.get("window") or 0
        rows = self.store.read(now - window, now + 60) if self.store and window else []
        calls = [r for r in rows if r["integration"] not in OWN]
        by = lambda **w: sum(r["calls"] for r in rows if all(r[k] == v for k, v in w.items()))
        out = []
        if rule_id in ("integration_success", "integration_down"):
            for name in sorted({r["integration"] for r in calls}):
                mine = [r for r in calls if r["integration"] == name]
                total, errors = sum(r["calls"] for r in mine), sum(r["calls"] for r in mine if r["outcome"] == "error")
                out.append((name, (total - errors) / total if rule_id == "integration_success" else total - errors, total))
        elif rule_id == "provider_errors":
            out = self._rate(rows, "provider", None, "error")
        elif rule_id == "provider_slow":
            mine = [r for r in rows if r["integration"] == "provider"]
            out = [("provider", host_insights.p95(mine), sum(r["calls"] for r in mine))] if mine else []
        elif rule_id == "sandbox_failures":
            out = self._rate(rows, "sandbox", "start", "error")
        elif rule_id == "sandbox_slow":
            mine = [r for r in rows if r["integration"] == "sandbox" and r["operation"] == "start"]
            out = [("sandbox", host_insights.p95(mine), sum(r["calls"] for r in mine))] if mine else []
        elif rule_id == "cache_low":
            amount = lambda op: sum(r["amount"] or 0 for r in rows if r["integration"] == "model" and r["operation"] == op)
            if amount("input"):
                out = [("all", amount("cached") / amount("input"), amount("input"))]
        elif rule_id == "queue_full":
            full = probe.get("running") is not None and probe["running"] >= probe["max"]
            self.saturated = (self.saturated or now) if full else None
            out = [("all", now - self.saturated, 1)] if self.saturated else []
        elif rule_id == "interrupted":
            out = [("all", by(integration="event", operation="interrupted"), 1)]
        elif rule_id == "delivery_failures":
            failed = by(integration="event", operation="pr_failed") + by(integration="event", operation="base_moved")
            opened = by(integration="task", operation="finished", outcome="pull_request_opened")
            if failed + opened:
                out = [("all", failed / (failed + opened), failed + opened)]
        elif rule_id == "merge_rate":
            clean, other = by(integration="task", operation="pr", outcome="merged_clean"), \
                by(integration="task", operation="pr", outcome="merged_edited") + by(integration="task", operation="pr", outcome="closed")
            if clean + other:
                out = [("all", clean / (clean + other), clean + other)]
        elif rule_id == "risky_rejected":
            rejected, allowed = by(integration="event", operation="approval", outcome="rejected"), by(integration="event", operation="approval", outcome="allowed")
            if rejected + allowed:
                out = [("all", rejected / (rejected + allowed), rejected + allowed)]
        elif rule_id == "signin_failures":
            out = [("all", by(integration="signin", operation="failure"), 1)]
        elif rule_id == "storage_full":
            if probe.get("storage") is not None:
                out = [("all", probe["storage"], 1)]
        elif rule_id == "prices_stale":
            age = self.prices.age_days() if self.prices else None
            out = [("all", age, 1)] if age is not None else []
        elif rule_id == "daily_spend" and self.prices:
            usd = 0.0
            for model in {r["target"] for r in rows if r["integration"] == "model"}:
                used = {op: sum(r["amount"] or 0 for r in rows if r["integration"] == "model" and r["target"] == model
                                and r["operation"] == op) for op in ("input", "output", "cached")}
                cost = self.prices.cost("", model, used)
                usd += cost["usd"] if cost else 0
            out = [("all", usd, 1)]
        return out

    @staticmethod
    def _rate(rows, integration, operation, outcome):
        mine = [r for r in rows if r["integration"] == integration and (operation is None or r["operation"] == operation)]
        total = sum(r["calls"] for r in mine)
        return [(integration, sum(r["calls"] for r in mine if r["outcome"] == outcome) / total, total)] if total else []

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
