"""The testing rules, enforced by the Host: the agent saying it is done is only a claim."""
import posixpath
import re
import shlex

from . import guards
from .git import git, patch_since

TEST_TIMEOUT = 600
TEST_SCRIPT = f"{guards.CONFIG_DIR}test.sh"
# how one failing test is named by unittest, pytest, go test, TAP and Jest output
_FAILURES = [re.compile(p, re.MULTILINE) for p in (
    r"^(?:FAIL|ERROR): (.+)$",
    r"^(?:FAILED|ERROR) (?!\()([^\s\[]+(?:\[.*?\](?= - |$))?)",
    r"^\s*--- FAIL: (\S+)",
    r"^\s*not ok \d+ - (.+?)(?: #.*)?$",
    r"^\s*● (.+)$",  # Jest
)]


# signs that some tests never ran, so a list of failures cannot be the whole story
_CUT_SHORT = re.compile(r"\[(?:build|setup) failed\]|stopping after \d+ failures?")


def _incomplete(code, output):
    # 124 is a timeout, 128 and above (or below zero) a signal
    return code < 0 or code == 124 or code >= 128 or bool(_CUT_SHORT.search(output))


def failing_tests(output):
    return {match.strip() for pattern in _FAILURES for match in pattern.findall(output)}


class Testing:
    # shortcut: this state lives in memory, rebuilding it from the Event log is ticket 06

    def __init__(self, task_id, log, sandbox, base, start):
        self.task_id, self.log, self.sandbox, self.base = task_id, log, sandbox, base
        self.start = start  # the repository's own commit, before setup
        self.command = None  # None until declared, "" when the repository has no tests
        self.from_repository = False
        self.baseline = (0, set())
        self.required = set()
        self.checks = {}  # path -> command
        self.patch = ""
        self.report = ""

    def use_repository_script(self):
        """A test script committed by the repository owner wins over anything the agent says."""
        if self.sandbox.run(f"git cat-file -e {self.start}:{TEST_SCRIPT}")[0]:
            return
        self._baseline(f"bash {TEST_SCRIPT}")
        self.from_repository = True

    def declare_tests(self, command):
        if self.from_repository:
            raise ValueError(f"the test command is set by the repository ({TEST_SCRIPT}): do not declare one")
        if self.command is not None:
            raise ValueError("the tests are already declared")
        if patch_since(self.sandbox, self.base):
            raise ValueError("declare the tests before changing any file: undo your changes first")
        command = command.strip()
        if not command:
            if guards.has_unit_tests(self.sandbox, self.start):
                raise ValueError("this repository has test files: find the command that runs them")
            self.command = ""
            return "noted: this repository has no tests"
        return self._baseline(command)

    def _baseline(self, command):
        code, output = self._run_staged(command)
        self.command, self.baseline = command, (code, failing_tests(output) if code else set())
        self.log.append(self.task_id, "baseline", command=command, exit_code=code,
                        failing=sorted(self.baseline[1]))
        return f"baseline exit code {code}\n{output}"

    def _run_staged(self, command):
        """Run tests on what is staged, then drop whatever the run itself wrote."""
        result = self.sandbox.run(command, timeout=TEST_TIMEOUT)
        git(self.sandbox, "checkout-index -a -f -q")  # unlike checkout, fine with an empty index
        # shortcut: output the run made undeletable is left behind rather than failing the Task
        self.sandbox.run("git clean -fdq")
        return result

    def require_passing(self, test):
        if test not in self.baseline[1]:
            failed = ", ".join(sorted(self.baseline[1])) or "none"
            raise ValueError(f"{test} did not fail in the baseline; the names that did: {failed}")
        self.required.add(test)
        return f"{test} must now pass"

    def write_file(self, path, content):
        if self.command is None:
            raise ValueError("call declare_tests before writing files")
        if posixpath.normpath(path) in self.checks:
            raise ValueError(f"{path} is a check test and will be removed: change it with write_check_test, "
                             "or put a test you want to keep in another file")
        self.sandbox.write_file(path, content)
        return "written"

    def write_check_test(self, path, content, command):
        if self.command is None:
            raise ValueError("call declare_tests before writing files")
        path = posixpath.normpath(path)
        if path not in self.checks:
            quoted = shlex.quote(path)
            in_repository = shlex.quote(f"{self.base}:{path}")
            if not self.sandbox.run(f"test -e {quoted} || git cat-file -e {in_repository}")[0]:
                raise ValueError(f"{path} already exists: a check test must be a new file")
        self.sandbox.write_file(path, content)
        self.checks[path] = command
        return "written"

    def verify(self, final_reply):
        """Return None if the work may become a pull request, otherwise what is wrong."""
        problem = self._verify(final_reply)
        self.log.append(self.task_id, "verification", passed=problem is None)
        return problem

    def remove_check_tests(self):
        for path in self.checks:
            self.sandbox.run(f"rm -f -- {shlex.quote(path)}")

    def _verify(self, final_reply):
        files = " ".join(shlex.quote(path) for path in self.checks)
        if files:
            git(self.sandbox, "add -A")
            git(self.sandbox, f"add -f --ignore-errors -- {files}")
        for command in self.checks.values():
            code, output = self._run_staged(command)
            if code:
                return f"check test `{command}` failed with exit code {code}:\n{output[-4000:]}"
        # the check tests as they are now, mode included, to put back if the attempt fails
        with_checks = git(self.sandbox, "write-tree").strip() if files else None
        self.remove_check_tests()
        # taken before the tests run, so that whatever they write stays out
        self.patch = patch_since(self.sandbox, self.base)
        problem = self._judge(final_reply) if self.patch else None
        if problem and files:
            git(self.sandbox, f"checkout -q {with_checks} -- {files}")
        return problem

    def _judge(self, final_reply):
        checks = "".join(f"\nTemporary check, passed then removed: `{c}`" for c in self.checks.values())
        if self.command is None:
            return "you changed files without declaring the tests: undo the changes, then call declare_tests"
        refused = guards.problem(self.sandbox, self.base, self.start)
        if refused:
            return refused
        if not self.command:
            if not final_reply.strip():
                return "this repository has no tests: say what you verified and how"
            self.report = f"## Verification\nThe repository has no tests. {final_reply}{checks}"
            return None
        code, output = self._run_staged(self.command)
        failing = failing_tests(output) if code else set()
        base_code, base_failing = self.baseline
        # shortcut: failures are told apart by name only; output we cannot read always blocks
        only_old = (code == base_code and failing and failing <= base_failing
                    and not _incomplete(code, output))
        required = failing & self.required
        if code and (not only_old or required):
            wrong = f"required tests still fail: {', '.join(sorted(required))}\n" if required else ""
            return f"{wrong}`{self.command}` failed with exit code {code}:\n{output[-4000:]}"
        if code:
            listed = "".join(f"\n- {name}" for name in sorted(failing))
            self.report = f"## Verification\n`{self.command}`: nothing newly fails.{checks}\n\n" \
                          f"## Pre-existing failures{listed}"
        else:
            self.report = f"## Verification\n`{self.command}` passed.{checks}"
        if not self.from_repository:
            self.report += f"\n\nThe test command was chosen by the agent; commit `{TEST_SCRIPT}` to fix it."
        return None
