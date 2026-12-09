import json
import sqlite3
import time
import zlib
from contextlib import closing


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
        # AUTOINCREMENT: the number of a removed output must never come to mean another one
        self._execute("CREATE TABLE IF NOT EXISTS outputs "
                      "(ref INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL, data BLOB NOT NULL)")

    def append(self, task_id, type, **data):
        self._execute("INSERT INTO events (task_id, event, at) VALUES (?, ?, ?)",
                      (task_id, json.dumps({"type": type, **data}), time.time()))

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
        self._execute("DELETE FROM outputs WHERE task_id = ?", (task_id,))

    def span(self, task_id):
        """(when the Task's first event, and its latest, were recorded); zeros for a log from before times."""
        first, last = self._execute("SELECT MIN(at), MAX(at) FROM events WHERE task_id = ?", (task_id,))[0]
        return first or 0, last or 0

    def tasks(self):
        return [row[0] for row in self._execute("SELECT task_id FROM events GROUP BY task_id ORDER BY MIN(seq)")]

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
