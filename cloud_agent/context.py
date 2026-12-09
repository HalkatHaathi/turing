"""Context items: text a person gives for a repository, found again by meaning and by exact words."""
import os
import re
import sqlite3
import threading
import time
import zlib
from contextlib import closing

PASSAGE = 1_600  # characters, about 400 tokens
OVERLAP = 200
# shortcut: one limit for typed text; the caps per file, folder, repository and Host come with ticket 10
MAX_TEXT = 100_000
BUCKETS = 1 << 20
BATCH = 16


def passages(text):
    """Pieces of about PASSAGE characters, cut at blank lines where they can be, each starting with the end of the last."""
    pieces = []
    for block in re.split(r"\n\s*\n", text.strip()):
        block = block.strip()
        pieces += [block[i:i + PASSAGE] for i in range(0, len(block), PASSAGE)]
    out, current = [], ""
    for piece in pieces:
        if current and len(current) + len(piece) + 2 > PASSAGE:
            out.append(current)
            current = current[-OVERLAP:] + "\n\n" + piece
        else:
            current = f"{current}\n\n{piece}" if current else piece
    return out + [current] if current else out


def sparse(text):
    """Word counts as a sparse vector: what finds an error code or a name that has no 'meaning' to match."""
    counts = {}
    for word in re.findall(r"\w+", text.lower()):
        bucket = zlib.crc32(word.encode()) % BUCKETS
        counts[bucket] = counts.get(bucket, 0) + 1
    return {"indices": list(counts), "values": [float(n) for n in counts.values()]}


class LocalEmbedder:
    """One small English model run on the Host (ONNX, no GPU). Vectors of another model cannot be compared with these."""
    name = "BAAI/bge-small-en-v1.5"

    def __init__(self):
        self._model = None

    def embed(self, texts):
        if self._model is None:
            try:
                from fastembed import TextEmbedding  # late: a Host without search never loads it
            except ImportError:
                raise RuntimeError("the embedding library is not installed (pip install fastembed)") from None
            # kept in the user's cache: the default folder is a temporary one, and the model would be fetched again
            self._model = TextEmbedding(self.name, cache_dir=os.path.expanduser("~/.cache/cloud-agent/embeddings"))
        return [vector.tolist() for vector in self._model.embed(texts)]


class Context:
    """The items, their indexing state, and search over the ones that are ready."""

    def __init__(self, path, embedder, index):
        self.path, self.embedder, self.index = f"{path}.context", embedder, index
        self._lock, self._threads = threading.Lock(), []
        self._execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, "
                      "title TEXT NOT NULL, text TEXT NOT NULL, added_by TEXT NOT NULL, added_at REAL NOT NULL, "
                      "state TEXT NOT NULL, reason TEXT)")
        self._execute("UPDATE items SET state = 'waiting' WHERE state = 'indexing'")  # a Host that stopped midway
        if self._execute("SELECT 1 FROM items WHERE state = 'waiting'"):
            self._start()

    def add(self, repo, title, text, by):
        if not (isinstance(text, str) and text.strip()):
            raise ValueError("give some text")
        if len(text) > MAX_TEXT:
            raise ValueError(f"that is {len(text)} characters; a typed item may have {MAX_TEXT}")
        title = (title or "").strip() or text.strip().splitlines()[0][:60]
        self._execute("INSERT INTO items (repo, title, text, added_by, added_at, state) VALUES (?,?,?,?,?, 'waiting')",
                      (repo, title[:200], text, by, time.time()))
        [(item,)] = self._execute("SELECT max(id) FROM items")
        self._start()
        return item

    def items(self, repo):
        rows = self._execute("SELECT id, title, added_by, added_at, state, reason, length(text) FROM items "
                             "WHERE repo = ? ORDER BY id", (repo,))
        return [dict(zip(("id", "title", "added_by", "added_at", "state", "reason", "chars"), row)) for row in rows]

    def read(self, item, repos):
        """(title, text) of an item of these repositories, or None."""
        marks = ",".join("?" * len(repos))
        rows = self._execute(f"SELECT title, text FROM items WHERE id = ? AND repo IN ({marks})", (item, *repos))
        return rows[0] if rows else None

    def count(self, repos):
        """(items ready, items in all) of these repositories."""
        marks = ",".join("?" * len(repos))
        [(ready, total)] = self._execute(
            f"SELECT coalesce(sum(state = 'ready'), 0), count(*) FROM items WHERE repo IN ({marks})", tuple(repos))
        return ready, total

    def search(self, request, repos, limit):
        """The best matching passages of the ready items of these repositories, best first. Raises if search is down."""
        if not self.count(repos)[0]:
            return []
        return self.index.search(self.embedder.embed([request])[0], sparse(request), list(repos), limit)

    def wait(self):
        for thread in list(self._threads):
            thread.join()

    def _start(self):
        thread = threading.Thread(target=self._index_waiting, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _index_waiting(self):
        with self._lock:  # one upload at a time: the model is the slow part and shares the Host with the Sandboxes
            while True:
                rows = self._execute("SELECT id, repo, title, text FROM items WHERE state = 'waiting' ORDER BY id LIMIT 1")
                if not rows:
                    return
                self._index(*rows[0])

    def _index(self, item, repo, title, text):
        self._execute("UPDATE items SET state = 'indexing' WHERE id = ?", (item,))
        try:
            pieces = passages(text)
            points = []
            for first in range(0, len(pieces), BATCH):
                batch = pieces[first:first + BATCH]
                for number, (piece, vector) in enumerate(zip(batch, self.embedder.embed(batch)), first):
                    points.append({"id": item * 1000 + number, "dense": vector, "sparse": sparse(piece),
                                   "payload": {"item": item, "repo": repo, "title": title, "text": piece,
                                               "model": self.embedder.name}})
            self.index.upsert(points)
            self._execute("UPDATE items SET state = 'ready', reason = NULL WHERE id = ?", (item,))
        except Exception as error:  # shown beside the item, so that nobody waits for what will not come
            self._execute("UPDATE items SET state = 'failed', reason = ? WHERE id = ?",
                          (f"{type(error).__name__}: {error}"[:300], item))

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
