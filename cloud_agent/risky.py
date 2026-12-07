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
    r"\bmv\b", r"\bcp\b", r"\bsed\s+(-\w*i|--in-place)",
]
_DELETERS = ("rm", "rmdir", "unlink")
_REPLACERS = ("mv", "cp")  # they overwrite or move away what is at their target
MAX_LENGTH = 5000  # longer than any command written by hand; and a bound on what a pattern must chew through
_COMPOUND = {";", "&&", "||", "|", "&", "(", ")", "\n"}
# these only show or search text, so a word in their arguments is not an action
_NESTED = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")  # shortcut: a hand-made check for the usual ReDoS shape
_HARMLESS = ("echo", "printf", "grep", "egrep", "rg", "cat", "ls", "man", "which")


def _matches(command, patterns):
    return any(re.search(pattern, command, re.IGNORECASE) for pattern in patterns)


def needs_approval(command, existing, patterns=DEFAULTS, root="/workspace/repo"):
    """Whether the command must wait for approval.

    `existing` is the paths that were in the repository before the Task, or a function giving them (asked only
    if needed); `root` is where the repository is in the Sandbox.
    """
    if len(command) > MAX_LENGTH:
        return True
    if not _matches(command, patterns):
        return False
    moved = False  # after a cd the paths mean something else
    names = existing if callable(existing) else (lambda: existing)
    for line in command.split("\n"):
        try:
            lexer = shlex.shlex(line, posix=True, punctuation_chars=";&|()")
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
        for parts in (p for p in simple if p):
            text = shlex.join(parts)
            # a substitution runs whatever is inside it, whatever the command around it is
            if parts[0] in _HARMLESS and "`" not in line and "$(" not in line and "<(" not in line:
                continue
            if _matches(text, patterns) and (moved or not _touches_only_new_files(parts, names, root)):
                return True
            moved = moved or parts[0] in ("cd", "pushd")
    return False


def _touches_only_new_files(parts, names, root):
    if parts[0] not in _DELETERS + _REPLACERS:
        return False
    targets = [p for p in parts[1:] if not p.startswith("-")]
    if parts[0] == "cp":
        targets = targets[-1:]  # copying leaves the source alone
    existing = None
    for target in targets:
        if any(c in target for c in "*?[]$`~{}"):  # not knowable before it runs
            return False
        path = posixpath.normpath(target)
        if path == root or path.startswith(root + "/"):
            path = posixpath.relpath(path, root)
        if path in ("/", ".") or path.startswith(".."):
            return False
        if path.startswith("/"):
            continue  # elsewhere on the Sandbox: not the repository's data
        existing = names() if existing is None else existing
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
            if _NESTED.search(pattern):
                raise ValueError(f"a repeated group inside a repeated group can hang a Task: {pattern}")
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
