"""Context items: text a person gives for a repository, found again by meaning and by exact words."""
import hashlib
import os
import re
import shutil
import sqlite3
import threading
import time
import zlib
from contextlib import closing
from pathlib import Path

PASSAGE = 1_600  # characters, about 400 tokens
OVERLAP = 200
# what the Host owner may change; the defaults of the spec. Typed text counts as a file.
CAPS = {"file_bytes": 10_000_000, "folder_files": 500, "folder_bytes": 50_000_000, "repo_bytes": 200_000_000,
        "repo_items": 1_000, "task_bytes": 50_000_000, "host_bytes": 5_000_000_000}
MAX_BYTES = CAPS["file_bytes"]
# left out of a folder, with the reason said: Git, dependencies, builds and caches
SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "target", "__pycache__", ".venv", "venv", ".next",
             ".gradle", ".tox", ".mypy_cache", ".pytest_cache", ".cache", "coverage", "bower_components", ".idea"}
LOCK_FILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "cargo.lock", "gemfile.lock", "composer.lock"}
TEXT_TYPES = {".txt", ".md", ".markdown", ".rst", ".adoc", ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".json",
              ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".html", ".htm", ".css", ".scss", ".xml", ".csv", ".tsv",
              ".sql", ".sh", ".bash", ".zsh", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".rb",
              ".php", ".swift", ".cs", ".lua", ".proto", ".graphql", ".tf", ".log", ".vue", ".svelte"}
TEXT_NAMES = {"readme", "makefile", "dockerfile", "license", "changelog", "notice", "authors", "codeowners"}
# files that hold secrets are not taken, whatever is in them; a secret inside an ordinary file cannot be told
SECRET_NAMES = re.compile(r"(^|/)(\.env(\..*)?|.*\.(pem|key|p12|pfx|keystore)|id_(rsa|dsa|ecdsa|ed25519)|\.npmrc|\.netrc)$", re.I)
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")


def skipped(path):
    """Why a file of a folder is left out, or None."""
    parts = path.replace("\\", "/").split("/")
    for part in parts[:-1]:
        if part in SKIP_DIRS:
            return f"inside {part}, a Git, dependency or build folder"
    name = parts[-1]
    if SECRET_NAMES.search(path):
        return "looks like a file of secrets"
    if name.lower() in LOCK_FILES:
        return "a lock file"
    dot = name.rfind(".")
    if not (dot > 0 and name[dot:].lower() in TEXT_TYPES or name.lower() in TEXT_NAMES):
        return f"unsupported type ({name[dot:] if dot > 0 else 'no extension'})"
    return None


BUCKETS = 1 << 20
BATCH = 16


def task_scope(task_id):
    """What the items of one Task are filed under: a scope no repository can be named."""
    return f"task:{task_id}"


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
    """The items, their indexing state, and search over what is indexed.

    An item has a live version (what is searched and read) and, while a change is being indexed, a pending one.
    The pending version replaces the live one only once it is wholly indexed.

    The text of every version is a file on the Host, `<db>.context-files/<item number>/<sha256 of the text>.txt`: the
    source of truth, from which the index can be rebuilt. Only numbers and hashes make up those paths, never a name
    that somebody uploaded.
    """

    COLUMNS = ("id", "repo", "title", "added_by", "added_at", "state", "reason", "version")

    def __init__(self, path, embedder, index, owner=None):
        self.path, self.embedder, self.index, self.owner = f"{path}.context", embedder, index, owner
        self.files = Path(f"{path}.context-files")
        self._lock, self._threads, self._admit = threading.Lock(), [], threading.Lock()
        self._execute("CREATE TABLE IF NOT EXISTS items (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, "
                      "title TEXT NOT NULL, text TEXT NOT NULL, added_by TEXT NOT NULL, added_at REAL NOT NULL, "
                      "state TEXT NOT NULL, reason TEXT)")
        have = [row[1] for row in self._execute("PRAGMA table_info(items)")]
        for column in ("version INTEGER NOT NULL DEFAULT 0", "hash TEXT NOT NULL DEFAULT ''", "next_title TEXT",
                       "next_text TEXT", "next_hash TEXT", "scope TEXT", "folder TEXT", "path TEXT",
                       "size INTEGER NOT NULL DEFAULT 0", "next_size INTEGER"):  # added over time
            if column.split()[0] not in have:
                self._execute(f"ALTER TABLE items ADD COLUMN {column}")
        if "version" not in have:  # from ticket 06
            self._execute("UPDATE items SET next_title = title, next_text = text, next_hash = '', state = 'waiting'")
        self._execute("UPDATE items SET scope = repo WHERE scope IS NULL")  # before Tasks could have items of their own
        self._execute("DELETE FROM items WHERE state = 'new'")  # added, but its file was never written
        for item, text, pending in self._execute("SELECT id, text, next_text FROM items WHERE text != '' OR next_text != ''"):
            for found in (text, pending):  # from before the text was kept in files
                if found:
                    self._put(item, found)
            self._execute("UPDATE items SET hash = CASE WHEN text != '' THEN ? ELSE hash END, text = '', "
                          "next_hash = CASE WHEN next_text != '' THEN ? ELSE next_hash END, next_text = NULL "
                          "WHERE id = ?", (_digest(text), _digest(pending or ""), item))
        self._execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")
        for item, digest in self._execute("SELECT id, hash FROM items WHERE size = 0 AND hash != ''"):
            self._execute("UPDATE items SET size = ? WHERE id = ?", (self._size(item, digest), item))  # from before sizes
        self._execute("UPDATE items SET state = 'waiting' WHERE state = 'indexing'")  # a Host that stopped midway
        if self._execute("SELECT 1 FROM items WHERE state = 'waiting'"):
            self._start()

    def check(self, name, title, text):
        """The title an upload would get, or ValueError saying why it would be refused."""
        return self._accepted(name, title, text)

    def add(self, repo, title, text, by, name=None, task=None):
        """An item for a repository, or for one Task of it (which only that Task can then see)."""
        title = self._accepted(name, title, text)
        with self._admit:  # the caps are checked and used up together
            self._within(task_scope(task) if task else repo, _size_of(text), 1)
            item = self._insert(repo, task_scope(task) if task else repo, title, text, by)
        self._start()
        return item

    def replace(self, item, title, text, by, name=None):
        """Index new content for an item; the old stays in use until the new is ready. The item's row, or None if
        nothing changed. Raises PermissionError, KeyError or ValueError."""
        row = self._row(item)
        self._may_change(row, by)
        title = self._accepted(name, title or row["title"], text)
        if row["version"] and row["hash"] == _digest(text) and row["title"] == title:
            return None  # the same, so it is not embedded again
        with self._admit:
            self._within(row["scope"], _size_of(text) - self._held(item), 0)
            self._stage(item, title, text)
        self._start()
        return row

    def delete(self, item, by):
        """Remove an item at once; its vectors are removed too, and hidden from searches even if that fails."""
        row = self._row(item)
        self._may_change(row, by)
        self._drop(item)
        return row

    def items(self, scope, person=None):
        """The items of a repository, or of a Task when given task_scope(its id)."""
        rows = self._execute("SELECT id, repo, coalesce(nullif(title, ''), next_title), added_by, added_at, state, "
                             "reason, version, folder, path, max(size, coalesce(next_size, 0)) "
                             "FROM items WHERE scope = ? ORDER BY id", (scope,))
        out = [dict(zip((*self.COLUMNS, "folder", "path", "chars"), row)) for row in rows]
        for item in out:
            item["can_change"] = person is not None and person in (item["added_by"], self.owner)
        return out

    def count(self, repos):
        """(items that can be searched, items in all) of these scopes: repositories, and a Task's own."""
        marks = ",".join("?" * len(repos))
        [(live, total)] = self._execute(
            f"SELECT coalesce(sum(version > 0), 0), count(*) FROM items WHERE scope IN ({marks})", tuple(repos))
        return live, total

    def read(self, item, repos):
        """(title, text) of the live version of an item of these repositories, or None."""
        marks = ",".join("?" * len(repos))
        rows = self._execute(f"SELECT title, hash FROM items WHERE id = ? AND version > 0 AND scope IN ({marks})",
                             (item, *repos))
        return (rows[0][0], self._text(item, rows[0][1])) if rows else None

    def search(self, request, repos, limit):
        """The best matching passages of the live items of these repositories, best first. Raises if search is down."""
        if not self.count(repos)[0]:
            return []
        marks = ",".join("?" * len(repos))
        live = dict(self._execute(f"SELECT id, version FROM items WHERE version > 0 AND scope IN ({marks})", tuple(repos)))
        found = self.index.search(self.embedder.embed([request])[0], sparse(request), list(repos), 2 * limit)
        # a replaced or deleted item's old passages may still be in the index for a moment
        return [hit for hit in found if live.get(hit["item"]) == hit.get("version")][:limit]

    def caps(self):
        return {**CAPS, **dict(self._execute("SELECT key, value FROM settings"))}

    def set_caps(self, values, by):
        """The Host owner changes caps; anything else raises. Returns the caps in force."""
        if not (self.owner and by == self.owner):
            raise PermissionError("only the Host owner may change the caps")
        if not (isinstance(values, dict) and values and set(values) <= set(CAPS)
                and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in values.values())):
            raise ValueError(f"give some of {', '.join(CAPS)} as whole numbers above zero")
        for key, value in values.items():
            self._execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = ?",
                          (key, value, value))
        return self.caps()

    def usage(self, scope):
        """What a scope (a repository, or a Task) holds, and what the whole Host holds."""
        [(items, size)] = self._execute("SELECT count(*), coalesce(sum(max(size, coalesce(next_size, 0))), 0) "
                                        "FROM items WHERE scope = ?", (scope,))
        return {"items": items, "bytes": size, "host_bytes": self._host_bytes()}

    def folders(self, scopes):
        """[(folder name, items that can be searched)] of these scopes, for telling the agent they exist."""
        marks = ",".join("?" * len(scopes))
        return [(name, count) for name, count in self._execute(
            f"SELECT folder, sum(version > 0) FROM items WHERE folder IS NOT NULL AND scope IN ({marks}) "
            "GROUP BY scope, folder ORDER BY folder", tuple(scopes))]

    def add_folder(self, repo, folder, files, by, task=None):
        """Make `folder` hold exactly these files, [{"path", "text"}]: new ones are added, the same paths replaced
        (unchanged ones are not embedded again), and paths no longer there removed. Unusable files are skipped and
        listed with the reason. Over a cap, or anything refused, changes nothing at all.

        Returns {"added", "replaced", "unchanged", "removed", "skipped": [(path, reason)], "gone": [rows]}."""
        scope = task_scope(task) if task else repo
        folder = (folder or "").strip()
        if not folder or "/" in folder or "\\" in folder or len(folder) > 100:
            raise ValueError("name the folder with up to 100 characters and no slashes")
        if not isinstance(files, list):
            raise ValueError("send the files as a list")
        accepted, left_out = {}, []
        for entry in files:
            path = str(entry.get("path", "")).replace("\\", "/").strip("/") if isinstance(entry, dict) else ""
            if not path or ".." in path.split("/"):
                continue
            reason = skipped(path)
            if not reason and not isinstance(entry.get("text"), str):
                reason = "could not be read as text"
            if not reason:
                try:
                    self._accepted(path, path, entry["text"])
                except ValueError as error:
                    reason = str(error)
            if reason:
                left_out.append((path, reason))
            elif path in accepted:
                left_out.append((path, "listed twice"))
            else:
                accepted[path] = entry["text"]
        if not accepted:
            raise ValueError("no file of this folder can be used" + (
                f": {left_out[0][0]} {left_out[0][1]}" + (f" and {len(left_out) - 1} more" if len(left_out) > 1 else "")
                if left_out else ""))
        with self._admit:
            old = {row[1]: row for row in self._execute(
                "SELECT id, path, added_by, state, hash, title, version FROM items WHERE scope = ? AND folder = ?",
                (scope, folder))}
            if old:
                first = next(iter(old.values()))
                if by != first[2] and not (self.owner and by == self.owner):
                    raise PermissionError(f"only {first[2]} or the Host owner may replace this folder")
                if any(row[3] in ("new", "waiting", "indexing") for row in old.values()):
                    raise ValueError("that folder is still being indexed: try again in a moment")
            caps = self.caps()
            total = sum(_size_of(text) for text in accepted.values())
            if len(accepted) > caps["folder_files"]:
                raise ValueError(f"a folder may have {caps['folder_files']} files; this has {len(accepted)}")
            if total > caps["folder_bytes"]:
                raise ValueError(f"a folder may be {_mb(caps['folder_bytes'])}; this is {_mb(total)}")
            freed = sum(self._held(row[0]) for row in old.values())
            self._within(scope, total - freed, len(accepted) - len(old))
            made = {"added": 0, "replaced": 0, "unchanged": 0}
            for path, text in accepted.items():
                title = f"{folder}/{path}"[:200]
                if path not in old:
                    self._insert(repo, scope, title, text, by, folder=folder, path=path)
                    made["added"] += 1
                elif old[path][4] == _digest(text) and old[path][5] == title and old[path][6]:
                    made["unchanged"] += 1
                else:
                    self._stage(old[path][0], title, text)
                    made["replaced"] += 1
            gone = [self._row(row[0]) for path, row in old.items() if path not in accepted]
            for row in gone:
                self._drop(row["id"])
        self._start()
        return {**made, "removed": len(gone), "skipped": left_out, "gone": gone}

    def delete_folder(self, repo, folder, by, task=None):
        """Remove a whole folder; the rows that were removed, none if there is no such folder."""
        scope = task_scope(task) if task else repo
        rows = [self._row(i) for (i,) in self._execute("SELECT id FROM items WHERE scope = ? AND folder = ?", (scope, folder))]
        if rows and by != rows[0]["added_by"] and not (self.owner and by == self.owner):
            raise PermissionError(f"only {rows[0]['added_by']} or the Host owner may delete this folder")
        for row in rows:
            self._drop(row["id"])
        return rows

    def wait_scope(self, scope, timeout):
        """Wait until the items of a scope are no longer being indexed, for a while at most."""
        end = time.monotonic() + timeout
        while time.monotonic() < end and self._execute(
                "SELECT 1 FROM items WHERE scope = ? AND state IN ('new', 'waiting', 'indexing')", (scope,)):
            time.sleep(0.2)

    def remove_task(self, task_id):
        """Remove every item of a Task, for when the Task is deleted."""
        scope = task_scope(task_id)
        for (item,) in self._execute("SELECT id FROM items WHERE scope = ?", (scope,)):
            self._drop(item)

    def rebuild(self):
        """Empty the index and index every item again from the text kept here, which is the source of truth."""
        self.index.reset()
        self._execute("UPDATE items SET next_title = title, next_hash = hash, version = 0, "
                      "state = 'waiting' WHERE version > 0")
        self._start()

    def wait(self):
        for thread in list(self._threads):
            thread.join()

    def _drop(self, item):
        """Remove an item at once; its vectors go too, and are hidden from searches even if that fails."""
        self._execute("DELETE FROM items WHERE id = ?", (item,))
        shutil.rmtree(self.files / str(item), ignore_errors=True)
        try:
            self.index.forget(item)
        except Exception:  # shortcut: leftovers are filtered out of every search, and go when the index is rebuilt
            pass

    def _insert(self, repo, scope, title, text, by, folder=None, path=None):
        self._execute("INSERT INTO items (repo, scope, title, text, hash, added_by, added_at, state, next_title, "
                      "next_hash, next_size, folder, path) VALUES (?, ?, '', '', '', ?, ?, 'new', ?, ?, ?, ?, ?)",
                      (repo, scope, by, time.time(), title, _digest(text), _size_of(text), folder, path))
        [(item,)] = self._execute("SELECT max(id) FROM items")
        try:
            self._put(item, text)
        except OSError:
            self._execute("DELETE FROM items WHERE id = ?", (item,))
            raise
        self._execute("UPDATE items SET state = 'waiting' WHERE id = ?", (item,))
        return item

    def _stage(self, item, title, text):
        """Queue new content for an item that is at rest; ValueError if it is not."""
        self._put(item, text)  # before the row says it exists
        changed = self._execute("UPDATE items SET next_title = ?, next_hash = ?, next_size = ?, state = 'waiting' "
                                "WHERE id = ? AND state IN ('ready', 'failed') RETURNING id",
                                (title, _digest(text), _size_of(text), item))
        self._tidy(item)
        if not changed:
            raise ValueError("that item is still being indexed: try again in a moment")

    def _held(self, item):
        rows = self._execute("SELECT max(size, coalesce(next_size, 0)) FROM items WHERE id = ?", (item,))
        return rows[0][0] if rows else 0

    def _host_bytes(self):
        return self._execute("SELECT coalesce(sum(max(size, coalesce(next_size, 0))), 0) FROM items")[0][0]

    def _within(self, scope, more_bytes, more_items):
        """ValueError naming the cap an upload would pass, with how much of it is used. Called under _admit."""
        caps, used = self.caps(), self.usage(scope)
        task = scope.startswith("task:")
        if not task and used["items"] + more_items > caps["repo_items"]:
            raise ValueError(f"a repository may have {caps['repo_items']} items; it has {used['items']} and this adds {max(more_items, 0)}")
        limit = caps["task_bytes" if task else "repo_bytes"]
        if used["bytes"] + more_bytes > limit:
            raise ValueError(f"{'a Task' if task else 'a repository'} may hold {_mb(limit)} of Context; "
                             f"it holds {_mb(used['bytes'])}, and this adds {_mb(max(more_bytes, 0))}")
        if used["host_bytes"] + more_bytes > caps["host_bytes"]:
            raise ValueError(f"this Host may keep {_mb(caps['host_bytes'])} of Context; it keeps {_mb(used['host_bytes'])}")

    def _accepted(self, name, title, text):
        """The title to keep, or ValueError saying why the upload is refused."""
        if not (isinstance(text, str) and text.strip()):
            raise ValueError("give some text")
        label = (name or title or "").replace("\\", "/").split("/")[-1].strip()  # only ever a label, never a path
        if name and SECRET_NAMES.search(name.replace("\\", "/")):
            raise ValueError(f"{label} looks like a file of secrets and is not taken")
        if PRIVATE_KEY.search(text):
            raise ValueError("this holds a private key and is not taken")
        if "\x00" in text:
            raise ValueError("this is not a text file")
        limit = self.caps()["file_bytes"]
        if len(text) > limit or _size_of(text) > limit:
            raise ValueError(f"a file may be {_mb(limit)}; this is more")
        return (title or label or text.strip().splitlines()[0])[:200].strip() or "Untitled"

    def _row(self, item):
        rows = self._execute("SELECT id, repo, scope, title, added_by, version, hash FROM items WHERE id = ?", (item,))
        if not rows:
            raise KeyError(item)
        return dict(zip(("id", "repo", "scope", "title", "added_by", "version", "hash"), rows[0]))

    def _may_change(self, row, by):
        if by != row["added_by"] and not (self.owner and by == self.owner):
            raise PermissionError(f"only {row['added_by']} or the Host owner may change this item")

    def _start(self):
        thread = threading.Thread(target=self._index_waiting, daemon=True)
        self._threads.append(thread)
        thread.start()

    def _index_waiting(self):
        with self._lock:  # one upload at a time: the model is the slow part and shares the Host with the Sandboxes
            while True:
                rows = self._execute("SELECT id, scope, version, next_title, next_hash FROM items "
                                     "WHERE state = 'waiting' ORDER BY id LIMIT 1")
                if not rows:
                    return
                self._index(*rows[0])

    def _index(self, item, scope, version, title, digest):
        self._execute("UPDATE items SET state = 'indexing' WHERE id = ?", (item,))
        new = version + 1
        try:
            pieces = passages(self._text(item, digest))
            points = []
            for first in range(0, len(pieces), BATCH):
                batch = pieces[first:first + BATCH]
                for number, (piece, vector) in enumerate(zip(batch, self.embedder.embed(batch)), first):
                    points.append({"id": (item * 1000 + new) * 100_000 + number, "dense": vector, "sparse": sparse(piece),
                                   "payload": {"item": item, "version": new, "repo": scope, "title": title, "text": piece,
                                               "model": self.embedder.name}})
            for first in range(0, len(points), 100):
                self.index.upsert(points[first:first + 100])
            self._execute("UPDATE items SET title = ?, hash = ?, version = ?, next_title = NULL, "
                          "next_hash = NULL, size = coalesce(next_size, size), next_size = NULL, state = 'ready', "
                          "reason = NULL WHERE id = ?", (title, digest, new, item))
            self._tidy(item)
        except Exception as error:  # shown beside the item, so that nobody waits for what will not come
            reason = f"{type(error).__name__}: {error}"[:300]
            if version:  # the earlier version is still the one in use
                self._execute("UPDATE items SET next_title = NULL, next_hash = NULL, next_size = NULL, state = 'ready', "
                              "reason = ? WHERE id = ?", (f"the change could not be indexed, so the earlier version is "
                                                          f"still used ({reason})", item))
                self._tidy(item)
            else:
                self._execute("UPDATE items SET state = 'failed', reason = ? WHERE id = ?", (reason, item))
            return
        try:
            self.index.forget(item, below=new)
        except Exception:  # shortcut: old passages are filtered out of every search, and go when the index is rebuilt
            pass

    def _file(self, item, digest):
        return self.files / str(int(item)) / f"{digest}.txt"

    def _put(self, item, text):
        """Keep a text on the Host: written whole, or not at all."""
        target = self._file(item, _digest(text))
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        part = target.with_suffix(f".{threading.get_ident()}.part")
        part.write_text(text, encoding="utf-8", errors="surrogatepass")
        os.replace(part, target)

    def _text(self, item, digest):
        return self._file(item, digest).read_text(encoding="utf-8", errors="surrogatepass")

    def _size(self, item, digest):
        try:
            return self._file(item, digest).stat().st_size
        except (OSError, TypeError):
            return 0

    def _tidy(self, item):
        """Remove the files of an item that no version, live or pending, needs any more."""
        rows = self._execute("SELECT hash, next_hash FROM items WHERE id = ?", (item,))
        needed = {f"{h}.txt" for h in (rows[0] if rows else ()) if h}
        for found in (self.files / str(item)).glob("*"):
            if found.name not in needed:
                found.unlink(missing_ok=True)

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()


class TaskView:
    """The Context as one Task sees it: the items of its repositories, and the ones added to this Task alone."""

    def __init__(self, context, task_id):
        self.context, self.scope = context, task_scope(task_id)

    def search(self, request, repos, limit):
        return self.context.search(request, [*repos, self.scope], limit)

    def count(self, repos):
        return self.context.count([*repos, self.scope])

    def read(self, item, repos):
        return self.context.read(item, [*repos, self.scope])


def _size_of(text):
    return len(text.encode("utf-8", "surrogatepass"))


def _mb(n):
    return f"{n / 1_000_000:.1f} MB" if n >= 100_000 else f"{n:,} bytes"


def _digest(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
