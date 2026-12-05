"""Changes the Host refuses whatever the tests say. Works on what is staged."""
import re
import shlex

from .git import git

CONFIG_DIR = ".cloud-agent/"
_TEST_FILE = re.compile(
    r"(?:^|/)(?:tests?|__tests__)/.*\.(?:py|[cm]?[jt]sx?|rs|rb|java|kt)$"
    r"|(?:^|/)test_[^/]*\.py$|_test\.(?:py|go|rb)$|\.(?:test|spec)\.[cm]?[jt]sx?$|Tests?\.(?:java|kt)$")
_CODE_FILE = re.compile(r"\.(?:py|[cm]?[jt]sx?|go|rs|rb|java|kt|swift|c|h|cc|cpp|cs|php)$")
_VENDORED = re.compile(r"(?:^|/)(?:node_modules|vendor|\.venv)/")
# shortcut: a test is recognised by the line that opens it, in Python, Go, JavaScript and Rust
_TEST_LINE = re.compile(r"^([-+])\s*(?:(?:async\s+)?def test|func Test|(?:it|test)\(|#\[test\])", re.MULTILINE)


def is_test_file(path):
    return bool(_TEST_FILE.search(path)) and not _VENDORED.search(path)


def has_unit_tests(sandbox, commit):
    return any(map(is_test_file, git(sandbox, f"ls-tree -r --name-only -z {commit}").split("\0")))


def problem(sandbox, base, start):
    """What is unacceptable about the staged changes since base, or None."""
    changes = _changes(sandbox, base)
    touched = [path for _, old, new in changes for path in (old, new)]
    config = sorted({path for path in touched if path.startswith(CONFIG_DIR)})
    if config:
        return f"{', '.join(config)}: files under {CONFIG_DIR} belong to the repository owner, undo the change"
    lost = sorted(old for status, old, new in changes
                  if is_test_file(old) and (status == "D" or not is_test_file(new)))
    if lost:
        return f"existing tests must not be removed, restore: {', '.join(lost)}"
    tests = [(old, new) for status, old, new in changes if status != "D" and is_test_file(new)]
    if tests:
        files = " ".join(shlex.quote(path) for pair in tests for path in set(pair))
        marks = _TEST_LINE.findall(git(sandbox, f"diff --cached -M -U0 --no-color --no-ext-diff --no-textconv {base} -- {files}"))
        if marks.count("-") > marks.count("+"):
            return "the change leaves fewer tests than before: restore the removed ones"
    code = [new for status, _, new in changes
            if status != "D" and _CODE_FILE.search(new) and not is_test_file(new)]
    if has_unit_tests(sandbox, start):
        if code and not tests:
            return f"this repository has unit tests: add unit tests for your change to {', '.join(code)}"
    elif any(status == "A" for status, _, new in changes if is_test_file(new)):
        return "this repository has no unit tests, so add none to it: use write_check_test instead"
    return None


def _changes(sandbox, base):
    """(status letter, old path, new path) for every staged change."""
    fields = iter(filter(None, git(sandbox, f"diff --cached --name-status -M -z {base}").split("\0")))
    changes = []
    for status in fields:
        old = next(fields)
        changes.append((status[0], old, next(fields) if status[0] in "RC" else old))
    return changes
