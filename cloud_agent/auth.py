"""Who is asking: sessions kept on the Host, sign-in with GitHub, and the made-up people of --dev-login."""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from cryptography.fernet import Fernet

from . import insights
from .providers import _master

SESSION_SECONDS = 30 * 86400
STATE_SECONDS = 600
SCOPES = "repo user:email"
DEV_PEOPLE = ("barnamoy", "alice", "jim")
_LOGIN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,38})")  # what GitHub allows, lower-cased


class SignInError(Exception):
    """A sign-in that did not work, in words fit for the person: never containing a token or a code. `kind` is the
    short label it is counted under."""

    def __init__(self, message, kind="other"):
        super().__init__(message)
        self.kind = kind


class Sessions:
    """Signed-in browsers. The cookie holds a random token; only its hash is kept, so a copy of the file signs nobody in."""

    def __init__(self, path=":memory:", clock=time.time):
        self.clock, self.lock, self.active = clock, threading.Lock(), {}
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS sessions (hash TEXT PRIMARY KEY, person TEXT NOT NULL, expires REAL NOT NULL)")
        if "started" not in [row[1] for row in self.db.execute("PRAGMA table_info(sessions)")]:
            self.db.execute("ALTER TABLE sessions ADD COLUMN started REAL")  # sessions from before have no start
        if str(path) != ":memory:":
            os.chmod(path, 0o600)

    @staticmethod
    def _hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def start(self, person):
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self.lock, self.db:
            for who, started in self.db.execute("SELECT person, started FROM sessions WHERE expires < ?", (now,)).fetchall():
                insights.record("signin", "session", SESSION_SECONDS if started is None else now - started, "expired", who=who)
            self.db.execute("DELETE FROM sessions WHERE expires < ?", (now,))
            self.db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)", (self._hash(token), person, now + SESSION_SECONDS, now))
        insights.record("signin", "session", 0, "started", who=person)
        return token

    def person(self, token):
        if not token:
            return None
        with self.lock:
            row = self.db.execute("SELECT person, expires FROM sessions WHERE hash = ?", (self._hash(token),)).fetchone()
        person = row[0] if row and row[1] > self.clock() else None
        hour = int(self.clock()) // 3600
        if person and self.active.get(person) != hour:  # once an hour is enough to say who was about
            self.active[person] = hour
            insights.record("signin", "active", 0, who=person)
        return person

    def end(self, token):
        with self.lock, self.db:
            found = self.db.execute("SELECT person, started FROM sessions WHERE hash = ?", (self._hash(token or ""),)).fetchone()
            self.db.execute("DELETE FROM sessions WHERE hash = ?", (self._hash(token or ""),))
        if found and found[1] is not None:
            insights.record("signin", "session", self.clock() - found[1], "ended", who=found[0])


class Tokens:
    """Each person's GitHub token, encrypted with the master key beside the database (as Provider keys are).

    Never listed, logged or given to a Sandbox; each sign-in replaces the one before."""

    def __init__(self, db_path):
        self.lock = threading.Lock()
        self._fernet = Fernet(_master(os.fspath(db_path)))
        path = f"{db_path}.tokens"
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS tokens (login TEXT PRIMARY KEY, token BLOB NOT NULL)")
        os.chmod(path, 0o600)

    def set(self, login, token):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO tokens VALUES (?, ?)", (login, self._fernet.encrypt(token.encode())))

    def get(self, login):
        with self.lock:
            row = self.db.execute("SELECT token FROM tokens WHERE login = ?", (login,)).fetchone()
        return self._fernet.decrypt(row[0]).decode() if row else None


class GitHubSignIn:
    """The OAuth App's sign-in: send the browser to GitHub, then turn the code it comes back with into a person."""

    def __init__(self, client_id, client_secret, redirect_uri, web="https://github.com", api="https://api.github.com",
                 clock=time.time):
        self.client_id, self.client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        self.web, self.api, self.clock = web.rstrip("/"), api.rstrip("/"), clock
        self._states, self._lock = {}, threading.Lock()

    def start(self):
        """Where to send the browser; `state` ties GitHub's answer to this sign-in and no other."""
        state = secrets.token_urlsafe(24)
        with self._lock:
            now = self.clock()
            self._states = {s: t for s, t in self._states.items() if t > now}
            self._states[state] = now + STATE_SECONDS
        query = urllib.parse.urlencode({"client_id": self.client_id, "redirect_uri": self.redirect_uri,
                                        "scope": SCOPES, "state": state})
        return f"{self.web}/login/oauth/authorize?{query}"

    def finish(self, state, code):
        """{"login", "emails" (verified, lower-cased), "token"} for the person GitHub says signed in."""
        with self._lock:
            valid = self._states.pop(state or "", 0) > self.clock()
        if not valid or not code:
            raise SignInError("that sign-in is not one this page started (or it took too long): try again", "bad_state")
        answer = self._call("POST", f"{self.web}/login/oauth/access_token", data={
            "client_id": self.client_id, "client_secret": self.client_secret, "code": code,
            "redirect_uri": self.redirect_uri})
        token = answer.get("access_token")
        if not token:
            raise SignInError("GitHub did not accept the sign-in: try again", "code_refused")
        login = str(self._call("GET", f"{self.api}/user", token=token).get("login", "")).lower()
        if not _LOGIN.fullmatch(login):
            raise SignInError("GitHub gave no usable name", "bad_login")
        emails = self._call("GET", f"{self.api}/user/emails", token=token)
        verified = sorted({e["email"].lower() for e in emails if isinstance(e, dict) and e.get("verified") and e.get("email")}) \
            if isinstance(emails, list) else []
        return {"login": login, "emails": verified, "token": token}

    def _call(self, method, url, data=None, token=None):
        headers = {"Accept": "application/json", "User-Agent": "cloud-agent"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        try:
            with insights.timed("github_oauth", "call"), urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=15) as response:
                return json.loads(response.read())
        except (OSError, ValueError, urllib.error.URLError):
            raise SignInError("GitHub could not be reached: try again", "unreachable") from None


def dev_email(name):
    return f"{name}@example.test"
