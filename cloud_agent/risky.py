"""Risky commands: the ones that destroy data or delete what existed before the Task.

The list catches mistakes; it is not a security boundary (a determined agent can write code that does the
same thing). Deleting files the agent created itself is never asked about.
"""
import os
import posixpath
import re
import shlex
import sqlite3
from contextlib import closing

DEFAULTS = [
    r"\brm\b", r"\brmdir\b", r"\bunlink\b", r"\bshred\b",
    r"\bgit\s+(reset\s+--hard|clean|restore|checkout\s+(--\s+)?\.|branch\s+-D|stash\s+(drop|clear))",
    r"\bgit\s+push\b.*(--force|-f\b|--delete|\s:\S)",
    r"\bdrop\s+(table|database|schema|index)\b", r"\btruncate\b", r"\bdelete\s+from\b",
    r"\bfind\b.*(-delete|-exec\s+rm)", r"\bmkfs\b", r"\bdd\b.*\bof=",
]
_DELETERS = ("rm", "rmdir", "unlink")
_COMPOUND = {";", "&&", "||", "|", "&", "(", ")", "\n"}
# these only show or search text, so a word in their arguments is not an action
_HARMLESS = ("echo", "printf", "grep", "egrep", "rg", "cat", "ls", "man", "which")


def _matches(command, patterns):
    return any(re.search(pattern, command, re.IGNORECASE) for pattern in patterns)


def needs_approval(command, existing, patterns=DEFAULTS):
    """Whether the command must wait for approval; `existing` is the paths that were there before the Task."""
    if not _matches(command, patterns):
        return False
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:  # cannot tell what it does
        return True
    simple, current = [], []
    for word in words:
        if word in _COMPOUND or set(word) <= set(";&|()"):
            simple.append(current)
            current = []
        else:
            current.append(word)
    simple.append(current)
    moved = False  # after a cd the paths mean something else
    for parts in (p for p in simple if p):
        if parts[0] in _HARMLESS:
            continue
        if _matches(shlex.join(parts), patterns) and (moved or not _deletes_only_new_files(parts, existing)):
            return True
        moved = moved or parts[0] in ("cd", "pushd")
    return False


def _deletes_only_new_files(parts, existing):
    if parts[0] not in _DELETERS:
        return False
    for target in (p for p in parts[1:] if not p.startswith("-")):
        if any(c in target for c in "*?[]$`~{}"):  # not knowable before it runs
            return False
        path = posixpath.normpath(target)
        if path.startswith("/") or path == "." or path.startswith(".."):
            if path in ("/", ".") or path.startswith(".."):
                return False
            continue  # elsewhere on the Sandbox: not the repository's data
        if path in existing or any(name.startswith(path + "/") for name in existing):
            return False
    return True


class RiskyList:
    """Each person's own patterns (the defaults until they change them)."""

    def __init__(self, db_path):
        self.path = f"{os.fspath(db_path)}.risky"
        self._execute("CREATE TABLE IF NOT EXISTS risky (owner TEXT, position INTEGER, pattern TEXT)")

    def get(self, owner):
        rows = self._execute("SELECT pattern FROM risky WHERE owner = ? ORDER BY position", (owner,))
        if rows:
            return [row[0] for row in rows if row[0]]
        return list(DEFAULTS)

    def set(self, owner, patterns):
        if len(patterns) > 200 or any(not isinstance(p, str) or len(p) > 300 for p in patterns):
            raise ValueError("too many or too long patterns")
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as error:
                raise ValueError(f"not a valid pattern: {pattern}: {error}") from None
        rows = [(owner, i, p) for i, p in enumerate(patterns)] or [(owner, 0, "")]  # an empty list is a list
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM risky WHERE owner = ?", (owner,))
            db.executemany("INSERT INTO risky VALUES (?, ?, ?)", rows)

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()
