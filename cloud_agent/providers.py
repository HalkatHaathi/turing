"""Each person's Providers: a name, a format, a model, an optional base URL and a key kept encrypted.

The key is encrypted with a master key kept in a file beside the database (or in
CLOUD_AGENT_MASTER_KEY), so a copy of the database alone reveals nothing. Keep that file out of backups
of the database if you want that to stay true. Keys are never listed, logged or given to a Sandbox.
"""
import ipaddress
import os
import re
import sqlite3
import tempfile
import urllib.parse
from contextlib import closing

from cryptography.fernet import Fernet, InvalidToken

from .provider import AnthropicProvider, OpenAIProvider, window_of

FORMATS = ("openai", "anthropic")
DEFAULT_URLS = {"openai": "https://openrouter.ai/api/v1", "anthropic": "https://api.anthropic.com"}
_NAME = re.compile(r"[\w .-]{1,40}")


def _make(format, model, key, base_url):
    return (AnthropicProvider if format == "anthropic" else OpenAIProvider)(
        key, model, base_url or DEFAULT_URLS[format])


def _master(path):
    if os.environ.get("CLOUD_AGENT_MASTER_KEY", "").strip():
        return os.environ["CLOUD_AGENT_MASTER_KEY"].strip().encode()
    key_file = f"{path}.key"
    if not os.path.exists(key_file):
        # written whole under a temporary name, then linked into place: no one ever sees half a key
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(os.path.abspath(key_file)), delete=False) as temporary:
            os.chmod(temporary.name, 0o600)
            temporary.write(Fernet.generate_key())
            temporary.flush()
            os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, key_file)  # fails if another process got there first
        except FileExistsError:
            pass
        finally:
            os.remove(temporary.name)
    with open(key_file, "rb") as existing:
        return existing.read().strip()


def _reaches_this_machine(base_url):
    """Whether a base URL names this machine or a private network: a person must not aim the Host at those."""
    host = (urllib.parse.urlsplit(base_url).hostname or "").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False  # shortcut: a name that resolves to a private address gets through; resolve it when that matters
    return not address.is_global


class ProviderStore:
    def __init__(self, db_path, make=None):
        self.path = f"{os.fspath(db_path)}.providers"
        self.make = make or _make
        try:
            self._fernet = Fernet(_master(os.fspath(db_path)))
        except ValueError:
            raise RuntimeError("the master key is not a valid key") from None
        self._execute("CREATE TABLE IF NOT EXISTS providers (owner TEXT, name TEXT, format TEXT, model TEXT, "
                      "base_url TEXT, key BLOB, PRIMARY KEY (owner, name))")
        have = [row[1] for row in self._execute("PRAGMA table_info(providers)")]
        for column in ("window", "compact_at"):  # empty means the default, as for Providers saved before these
            if column not in have:
                self._execute(f'ALTER TABLE providers ADD COLUMN "{column}" INTEGER')

    def add(self, owner, name, format, model, key, base_url="", window=None, compact_at=None):
        """window is the model's context in tokens; compact_at the percentage of it at which compaction starts."""
        for value, low, high, wanted in ((window, 8_000, 10_000_000, "the context window is from 8000 tokens"),
                                         (compact_at, 10, 50, "compaction starts between 10 and 50 percent")):
            if value is not None and not (type(value) is int and low <= value <= high):
                raise ValueError(wanted)
        if not key.strip():  # an edit that keeps the saved key
            saved = self._execute("SELECT format, base_url, key FROM providers WHERE owner = ? AND name = ?",
                                  (owner, name))
            if saved:
                # a saved key goes only where it already went, or changing the address would reveal it
                if saved[0][:2] != (format, base_url.strip()):
                    raise ValueError("enter the key again to change the format or base URL")
                key = self._fernet.decrypt(saved[0][2]).decode()
        if not _NAME.fullmatch(name) or format not in FORMATS or not model.strip() or not key.strip():
            raise ValueError("give a name, a format (openai or anthropic), a model and a key")
        if base_url.strip() and not re.fullmatch(r"https?://[^\s\"'<>]+", base_url.strip()):
            raise ValueError("the base URL must be a plain web address (no quotes or spaces)")
        if base_url.strip() and _reaches_this_machine(base_url):
            raise ValueError("the base URL must be a server on the internet, not this machine or a private network")
        self.make(format, model.strip(), key, base_url.strip())  # refuses what could not be used
        self._execute("INSERT OR REPLACE INTO providers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                      (owner, name, format, model.strip(), base_url.strip(), self._fernet.encrypt(key.strip().encode()),
                       window, compact_at))

    def names(self, owner):
        rows = self._execute('SELECT name, format, model, base_url, "window", compact_at FROM providers '
                             "WHERE owner = ? ORDER BY name", (owner,))
        return [{"name": n, "format": f, "model": m, "base_url": u, "window": w or window_of(m),
                 "compact_at": c or 50, "set_window": w, "set_compact_at": c} for n, f, m, u, w, c in rows]

    def remove(self, owner, name):
        self._execute("DELETE FROM providers WHERE owner = ? AND name = ?", (owner, name))

    def build(self, owner, name):
        rows = self._execute('SELECT format, model, base_url, key, "window", compact_at FROM providers '
                             "WHERE owner = ? AND name = ?", (owner, name))
        if not rows:
            raise KeyError(name)
        format, model, base_url, token, window, compact_at = rows[0]
        try:
            key = self._fernet.decrypt(token).decode()
        except InvalidToken:
            raise RuntimeError("the stored keys cannot be decrypted with this master key") from None
        provider = self.make(format, model, key, base_url)
        if window:
            provider.window = window
        if compact_at:
            provider.compact_at = compact_at / 100
        return provider

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
