"""Who may be here and who may watch whom: Teammates, and the Invites they give each other."""
import json
import os
import re
import sqlite3
import threading
import time

_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class People:
    """A person enters the first time only if a verified email of theirs is an Invite from someone, or is in `bootstrap`
    (the first people the Host is set up for). After that they stay a Teammate whatever happens to Invites, which only
    say who may watch whose Tasks: one way, and never passed on."""

    def __init__(self, path=":memory:", bootstrap=(), admins=()):
        self.bootstrap = {e.strip().lower() for e in bootstrap if e.strip()}
        self.admins = {e.strip().lower() for e in admins if e.strip()}  # who may see Host insights: not the same as bootstrap
        self.lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(
            "CREATE TABLE IF NOT EXISTS people (login TEXT PRIMARY KEY, emails TEXT NOT NULL, joined REAL NOT NULL);"
            "CREATE TABLE IF NOT EXISTS invites (inviter TEXT NOT NULL, email TEXT NOT NULL, created REAL NOT NULL, "
            "PRIMARY KEY (inviter, email));")
        if str(path) != ":memory:":
            os.chmod(path, 0o600)

    def admit(self, login, emails):
        """Whether this person may be here; remembers their verified emails, which is how Invites find them."""
        emails = sorted({e.lower() for e in emails})
        with self.lock, self.db:
            known = self.db.execute("SELECT 1 FROM people WHERE login = ?", (login,)).fetchone()
            if not known:
                marks = ",".join("?" * len(emails))
                invited = emails and self.db.execute(
                    f"SELECT 1 FROM invites WHERE email IN ({marks})", emails).fetchone()
                if not (invited or self.bootstrap & set(emails)):
                    return False
            self.db.execute("INSERT INTO people VALUES (?, ?, ?) ON CONFLICT(login) DO UPDATE SET emails = excluded.emails",
                            (login, json.dumps(emails), time.time()))
        return True

    def _emails(self, login):
        row = self.db.execute("SELECT emails FROM people WHERE login = ?", (login,)).fetchone()
        return json.loads(row[0]) if row else []

    def is_admin(self, login):
        """Whether a verified email this person signed in with is one of the Host's Admins'."""
        with self.lock:
            return bool(self.admins & set(self._emails(login)))

    def logins(self):
        with self.lock:
            return [row[0] for row in self.db.execute("SELECT login FROM people ORDER BY login")]

    def invite(self, inviter, email):
        email = (email or "").strip().lower()
        if len(email) > 254 or not _EMAIL.fullmatch(email):
            raise ValueError("give an email address")
        with self.lock, self.db:
            if email in self._emails(inviter):
                raise ValueError("that is your own address")
            self.db.execute("INSERT OR IGNORE INTO invites VALUES (?, ?, ?)", (inviter, email, time.time()))

    def uninvite(self, inviter, email):
        with self.lock, self.db:
            self.db.execute("DELETE FROM invites WHERE inviter = ? AND email = ?", (inviter, (email or "").strip().lower()))

    def invited(self, inviter):
        """Whom this person has invited, and whether each has signed in yet."""
        with self.lock:
            rows = self.db.execute("SELECT email FROM invites WHERE inviter = ? ORDER BY created", (inviter,)).fetchall()
            here = {e for (raw,) in self.db.execute("SELECT emails FROM people") for e in json.loads(raw)}
        return [{"email": email, "signed_in": email in here} for (email,) in rows]

    def invited_me(self, login):
        with self.lock:
            emails = self._emails(login)
            marks = ",".join("?" * len(emails))
            rows = self.db.execute(f"SELECT DISTINCT inviter FROM invites WHERE email IN ({marks}) ORDER BY inviter",
                                   emails).fetchall() if emails else []
        return [inviter for (inviter,) in rows]

    def can_watch(self, viewer, owner):
        """The viewer is the owner, or the owner invited an email of the viewer's. One way, and not passed on."""
        if viewer == owner:
            return True
        with self.lock:
            emails = self._emails(viewer)
            marks = ",".join("?" * len(emails))
            return bool(emails and self.db.execute(
                f"SELECT 1 FROM invites WHERE inviter = ? AND email IN ({marks})", [owner, *emails]).fetchone())
