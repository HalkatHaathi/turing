"""Scheduled work: a request that is turned into a Task every so often."""
import json
import sqlite3
import uuid
from contextlib import closing

EVERY = {"hour": 60, "day": 24 * 60, "week": 7 * 24 * 60}


class Automations:
    def __init__(self, path):
        self.path = f"{path}.automations"
        self._execute("CREATE TABLE IF NOT EXISTS automations (id TEXT PRIMARY KEY, creator TEXT NOT NULL, "
                      "name TEXT NOT NULL, repo TEXT NOT NULL, request TEXT NOT NULL, provider TEXT, "
                      "review INTEGER NOT NULL, every_minutes INTEGER NOT NULL, next_run REAL NOT NULL, "
                      "last_task TEXT)")
        if "attach" not in [row[1] for row in self._execute("PRAGMA table_info(automations)")]:
            self._execute("ALTER TABLE automations ADD COLUMN attach TEXT NOT NULL DEFAULT '[]'")

    def add(self, creator, name, repo, request, every_minutes, now, provider=None, review=False, attach=()):
        if every_minutes < 1:
            raise ValueError("it must run at least every minute")
        auto_id = uuid.uuid4().hex[:10]
        self._execute("INSERT INTO automations (id, creator, name, repo, request, provider, review, every_minutes, "
                      "next_run, last_task, attach) VALUES (?,?,?,?,?,?,?,?,?,NULL,?)",
                      (auto_id, creator, name, repo, request, provider, int(review), every_minutes,
                       now + every_minutes * 60, json.dumps(list(attach))))
        return auto_id

    def list(self, creator):
        return self._rows("WHERE creator = ? ORDER BY rowid", (creator,))

    def get(self, creator, auto_id):
        found = self._rows("WHERE creator = ? AND id = ?", (creator, auto_id))
        return found[0] if found else None

    def remove(self, creator, auto_id):
        return bool(self.get(creator, auto_id)) and not self._execute(
            "DELETE FROM automations WHERE creator = ? AND id = ?", (creator, auto_id)) and True

    def due(self, now):
        return self._rows("WHERE next_run <= ? ORDER BY next_run", (now,))

    def ran(self, auto_id, now, task_id):
        """Note a run; the next one is a whole period from now, so missed periods are not made up."""
        self._execute("UPDATE automations SET next_run = ? + every_minutes * 60, last_task = ? WHERE id = ?",
                      (now, task_id, auto_id))

    def _rows(self, where, args=()):
        names = ("id", "creator", "name", "repo", "request", "provider", "review", "every_minutes", "next_run",
                 "last_task", "attach")
        rows = self._execute(f"SELECT {', '.join(names)} FROM automations {where}", args)
        return [{**dict(zip(names, row)), "review": bool(row[6]), "attach": json.loads(row[10])} for row in rows]

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
