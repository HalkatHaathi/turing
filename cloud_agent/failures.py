"""The Failure log (ADR 0017): why calls and Tasks failed, grouped, with each message checked before it is kept.

A message is cleaned by `scrub` (local, always), then by a short model check run on the person's own Provider; if the check
cannot run or answers oddly, only the error kind is kept. Nothing unchecked is stored: a message waits in memory.
"""
import hashlib
import json
import queue
import re
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing

from . import insights

KEEP_DAYS, MAX_GROUPS, CHECKS_PER_HOUR, LONG = 30, 500, 20, 300
_MIME = ("application", "text", "image", "audio", "video", "multipart", "font", "model")
_SECRETS = re.compile(
    r"(?i)(?:bearer|basic|token|authorization[:=]?)\s+[A-Za-z0-9._~+/=-]{8,}"
    r"|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{8,}|\bgh[pousr]_[A-Za-z0-9]{16,}|\bgithub_pat_\w{16,}|\bxox[abprs]-[\w-]{8,}|\bxapp-[\w-]{8,}"
    r"|\bglc_[A-Za-z0-9+/=_-]{8,}|\bAKIA[0-9A-Z]{12,}|\beyJ[\w-]{8,}\.[\w-]{4,}(?:\.[\w-]*)?"
    r"|\b(?:sk|pk|rk)-[\w-]*(?:\.{3}|…)[\w-]*|[\w-]*\*{3,}[\w-]*"  # a key the service masked itself still shows its ends
    r"|(?i:(?:api[_-]?key|secret|password|passwd|token)[\"']?\s*[=:]\s*)\S+")
_URL = re.compile(r"\b([a-z][a-z0-9+.-]*)://(?:[^/\s@]*@)?([^/\s:?#]+)(?::\d+)?[^\s]*")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_PATH = re.compile(r"(?<![\w:])(?:~|\.{0,2})(?:/[\w.@+=,-]+){2,}/?")
_IP = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b|\b(?:[0-9a-f]{1,4}:){3,}[0-9a-f:]*\b", re.I)
_REPO = re.compile(r"(?<![\w/.-])([A-Za-z0-9][\w.-]*)/([A-Za-z0-9][\w.-]*)(?![\w/-])")
_RANDOM = re.compile(r"\b(?=[A-Za-z0-9+/_=-]*\d)(?=[A-Za-z0-9+/_=-]*[A-Za-z])[A-Za-z0-9+/_=-]{20,}\b|\b[0-9a-f]{16,}\b", re.I)


def scrub(text):
    """The message with what could identify a person or open a door taken out, and cut to a short length."""
    text = " ".join(str(text or "").split())
    text = _SECRETS.sub("<secret>", text)
    text = _URL.sub(lambda m: f"{m.group(1)}://{m.group(2)}", text)  # keeps the host: it says which service
    text = _EMAIL.sub("<email>", text)
    text = _PATH.sub("<path>", text)
    text = _IP.sub("<ip>", text)
    text = _REPO.sub(lambda m: m.group(0) if m.group(1).lower() in _MIME else "<repo>", text)
    text = _RANDOM.sub("<secret>", text)
    return text[:LONG]


PROMPT = ("Remove any personal or sensitive data from this error message: names, usernames, emails, tokens, keys, passwords, "
          "addresses, hostnames of private systems, file paths, repository names, and any code or file contents. Keep what "
          "the error means. Answer with only the cleaned message, on one line, in at most 200 characters. If nothing "
          "useful can be kept, answer NONE.\n\nError message: ")


def model_check(provider, text):
    """The cleaned text from the model, or None where it cannot be trusted."""
    try:
        answer = provider.complete([{"role": "user", "text": PROMPT + text}], [])["text"]
    except Exception:
        return None
    answer = " ".join((answer or "").split())
    if not answer or answer.upper().rstrip(".") == "NONE" or len(answer) > 2 * LONG:
        return None
    return scrub(answer)  # the model's own answer is filtered too


JEV_MODEL, JEV_LEVEL = "~typesafe/jev-latest", 0.5
JEV_QUESTION = {"sensitive": {"type": "noul", "instructions": (
    "Does this error message still contain personal or sensitive data: a person's name, email, username, token, key, "
    "password, private address, file path, repository name, or code or file contents? Placeholders such as <email>, "
    "<path>, <repo>, <ip> or <secret> mean the data was already removed and are fine."),
    "criteria": {"true": "It contains such data", "false": "It only describes what failed"}}}


def jev_check(key, base_url, model=JEV_MODEL):
    """A check that asks OpenRouter's Jev one typed question: does the (already filtered) message still hold anything personal?
    Below the level the filtered text is kept as it is; at or above it, or on any error, nothing is (only the kind)."""
    def check(login, text):
        body = json.dumps({"model": model, "state": [text], "questions": JEV_QUESTION}).encode()
        request = urllib.request.Request(base_url.rstrip("/") + "/decisions", body,
                                         {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        try:
            with insights.timed("jev", "decisions"), urllib.request.urlopen(request, timeout=20) as response:
                chance = json.loads(response.read(10_000))["answers"]["sensitive"]["noul"]
        except Exception:  # a key never reaches a message: the error is dropped, and the kind alone is kept
            return None
        return text if isinstance(chance, (int, float)) and chance < JEV_LEVEL else None
    return check


class FailureLog:
    def __init__(self, path, store, check=None, clock=time.time, sync=False):
        """`check(login, text)` is the model check, returning cleaned text or None; without one only the kind is kept."""
        self.path, self.store, self.check, self.clock, self.sync = f"{path}.failures", store, check, clock, sync
        self.waiting, self.done, self.lock, self.work = {}, [], threading.Lock(), None
        self._execute("CREATE TABLE IF NOT EXISTS failures (key TEXT PRIMARY KEY, who TEXT NOT NULL, integration TEXT NOT NULL, "
                      "operation TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL, state TEXT NOT NULL, "
                      "count INTEGER NOT NULL, first REAL NOT NULL, last REAL NOT NULL, task_id TEXT NOT NULL)")

    def record(self, integration, operation, kind, message="", who=None, task_id=None):
        """Count one failure. `who` is the login of the person it happened to, if any (never stored as is)."""
        integration, operation, kind = insights.word(integration), insights.word(operation), insights.word(kind)
        shape = re.sub(r"\d+", "#", scrub(message))
        person = self.store.person_id(who) if who else ""
        key = hashlib.sha256(json.dumps([person, integration, operation, kind, shape]).encode()).hexdigest()[:32]
        now = self.clock()
        task = insights.word(task_id)
        with self.lock:
            if self._execute("SELECT 1 FROM failures WHERE key = ?", (key,)):
                return self._execute("UPDATE failures SET count = count + 1, last = ?, task_id = ? WHERE key = ?", (now, task, key))
            grouped = self._execute("SELECT COUNT(*) FROM failures")[0][0]
            if grouped >= MAX_GROUPS:
                self._execute("DELETE FROM failures WHERE key IN (SELECT key FROM failures ORDER BY last LIMIT ?)", (grouped - MAX_GROUPS + 1,))
            asked = self.check and shape and len([t for t in self.done if now - t < 3600]) < CHECKS_PER_HOUR
            self._execute("INSERT INTO failures VALUES (?, ?, ?, ?, ?, '', ?, 1, ?, ?, ?)",
                          (key, person, integration, operation, kind, "pending" if asked else "kind_only", now, now, task))
            if asked:
                self.done.append(now)
                self.done = [t for t in self.done if now - t < 3600]
                self.waiting[key] = (who, scrub(message))
        if asked:
            self._start(key) if self.sync else self._later(key)

    def _later(self, key):
        if self.work is None:
            self.work = queue.Queue()
            threading.Thread(target=self._worker, daemon=True).start()
        self.work.put(key)

    def _worker(self):
        while True:
            self._start(self.work.get())

    def _start(self, key):
        who, text = self.waiting.pop(key, (None, None))
        try:
            with insights.working_for(insights.CHECKING, None):
                cleaned = self.check(who, text) if text else None
        except Exception:
            cleaned = None
        cleaned = scrub(cleaned) if cleaned else None
        self._execute("UPDATE failures SET message = ?, state = ? WHERE key = ?",
                      (cleaned or "", "checked" if cleaned else "kind_only", key))

    def groups(self, person=None):
        """Newest first. For a person: only their own, with the Task each came from. For the Admin (None): all, with no Task."""
        mine = ("WHERE who = ?", (self.store.person_id(person),)) if person else ("", ())
        rows = self._execute(f"SELECT integration, operation, kind, message, state, count, first, last, task_id FROM failures "
                             f"{mine[0]} ORDER BY last DESC", mine[1])
        names = ("integration", "operation", "kind", "message", "state", "count", "first", "last", "task_id")
        return [{k: v for k, v in zip(names, row) if person or k != "task_id"} for row in rows]

    def prune(self):
        self._execute("DELETE FROM failures WHERE last < ?", (self.clock() - KEEP_DAYS * 86400,))

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
