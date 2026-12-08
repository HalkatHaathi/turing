import json
import sqlite3
import time
from contextlib import closing


class EventLog:
    """Append-only record of everything that happened in each Task."""

    def __init__(self, path):
        self.path = str(path)
        self._execute("CREATE TABLE IF NOT EXISTS events "
                      "(seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL, event TEXT NOT NULL)")
        if "at" not in [row[1] for row in self._execute("PRAGMA table_info(events)")]:
            self._execute("ALTER TABLE events ADD COLUMN at REAL")  # logs from before this have no times

    def append(self, task_id, type, **data):
        self._execute("INSERT INTO events (task_id, event, at) VALUES (?, ?, ?)",
                      (task_id, json.dumps({"type": type, **data}), time.time()))

    def read(self, task_id):
        rows = self._execute("SELECT event FROM events WHERE task_id = ? ORDER BY seq", (task_id,))
        return [json.loads(row[0]) for row in rows]

    def span(self, task_id):
        """(when the Task's first event, and its latest, were recorded); zeros for a log from before times."""
        first, last = self._execute("SELECT MIN(at), MAX(at) FROM events WHERE task_id = ?", (task_id,))[0]
        return first or 0, last or 0

    def tasks(self):
        return [row[0] for row in self._execute("SELECT task_id FROM events GROUP BY task_id ORDER BY MIN(seq)")]

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
