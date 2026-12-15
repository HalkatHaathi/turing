"""What a model costs per million tokens: from one public price list, or as a person set it. Always an estimate.

The list is fetched the first time a model is wanted and again once a week, in the background, and what is found is
kept with its date. A model the list does not know has no price, and its Tasks show tokens only.
"""
import json
import os
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing

from . import insights

LIST_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
STALE, RETRY = 7 * 86400, 3600
MAX_LIST = 20_000_000


def _fetch():
    request = urllib.request.Request(LIST_URL, headers={"User-Agent": "cloud-agent"})
    with insights.timed("prices", "fetch"), urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read(MAX_LIST))


class Prices:
    def __init__(self, db_path, fetch=_fetch, clock=time.time):
        self.path, self.fetch, self.clock = f"{os.fspath(db_path)}.prices", fetch, clock
        self.lock, self.failed = threading.Lock(), {}
        # owner "" is the list; a person's own price is kept under their login
        self._execute("CREATE TABLE IF NOT EXISTS prices (owner TEXT NOT NULL, model TEXT NOT NULL, input REAL, "
                      "output REAL, cached REAL, at REAL NOT NULL, PRIMARY KEY (owner, model))")

    def ensure(self, model):
        """Look the model up in the list unless that was done this week. Never raises: no price is a fine answer."""
        with self.lock:
            row = self._execute("SELECT at FROM prices WHERE owner = '' AND model = ?", (model,))
            now = self.clock()
            if (row and now - row[0][0] < STALE) or now - self.failed.get(model, 0) < RETRY:
                return
            try:
                found = _lookup(self.fetch(), model)
            except Exception:  # unreachable, or a list that changed shape: try again in an hour
                self.failed[model] = now
                return
            self._execute("INSERT OR REPLACE INTO prices VALUES ('', ?, ?, ?, ?, ?)", (model, *found, now))

    def age_days(self):
        """How old the oldest price taken from the list is, in days, or None where none has been."""
        oldest = self._execute("SELECT MIN(at) FROM prices WHERE owner = ''")[0][0]
        return None if oldest is None else (self.clock() - oldest) / 86400

    def refresh_due(self):
        """Look up again every listed model whose price is a week old, so that no one has to ask for it first."""
        for (model,) in self._execute("SELECT model FROM prices WHERE owner = '' AND at < ?", (self.clock() - STALE,)):
            self.ensure(model)

    def ensure_later(self, model):
        threading.Thread(target=self.ensure, args=(model,), daemon=True).start()

    def set(self, owner, model, input, output, cached=None):
        """A person's own price, per million tokens; it stands in place of the list's for them."""
        values = [input, output] + ([cached] if cached is not None else [])
        if not owner or not all(type(v) in (int, float) and 0 <= v <= 100_000 for v in values):
            raise ValueError("give the price per million tokens, in dollars, for input and output")
        self._execute("INSERT OR REPLACE INTO prices VALUES (?, ?, ?, ?, ?, ?)",
                      (owner, model, input, output, cached, self.clock()))

    def clear(self, owner, model):
        self._execute("DELETE FROM prices WHERE owner = ? AND model = ? AND owner != ''", (owner, model))

    def price(self, owner, model):
        """{"input", "output", "cached", "date", "source"} per million tokens, or None: no price is known."""
        rows = self._execute("SELECT owner, input, output, cached, at FROM prices WHERE model = ? AND owner IN (?, '') "
                             "AND input IS NOT NULL ORDER BY owner DESC LIMIT 1", (model, owner))
        listed = self._execute("SELECT at FROM prices WHERE owner = '' AND model = ?", (model,))
        if not listed or self.clock() - listed[0][0] >= STALE:
            self.ensure_later(model)  # for next time; this answer is not held up
        if not rows:
            return None
        who, input, output, cached, at = rows[0]
        return {"input": input, "output": output, "cached": cached, "date": at, "source": "yours" if who else "list"}

    def cost(self, owner, model, used):
        """What `used` ({"input", "output", "cached"} tokens; cached is part of input) came to, or None. An estimate."""
        price = self.price(owner, model) if model else None
        if not price:
            return None
        cached = min(used["cached"], used["input"])
        cached_price = price["input"] if price["cached"] is None else price["cached"]
        usd = ((used["input"] - cached) * price["input"] + cached * cached_price + used["output"] * price["output"]) / 1e6
        return {"usd": round(usd, 6), "estimated": True, "price_date": price["date"], "source": price["source"]}

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()


def _lookup(listing, model):
    """(input, output, cached) dollars per million tokens of a model in the list, or Nones. Routers put a maker before
    a slash, and the list names some models with one."""
    short = model.rsplit("/", 1)[-1]
    for name in (model, short, f"anthropic/{short}", f"openai/{short}"):
        entry = listing.get(name)
        if isinstance(entry, dict) and isinstance(entry.get("input_cost_per_token"), (int, float)) \
                and isinstance(entry.get("output_cost_per_token"), (int, float)):
            cached = entry.get("cache_read_input_token_cost")
            return (round(entry["input_cost_per_token"] * 1e6, 6), round(entry["output_cost_per_token"] * 1e6, 6),
                    round(cached * 1e6, 6) if isinstance(cached, (int, float)) else None)
    return None, None, None
