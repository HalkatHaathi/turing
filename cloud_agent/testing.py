"""The testing rules, enforced by the Host: the agent saying it is done is only a claim."""
import re
import shlex

from .git import git, patch_since

TEST_TIMEOUT = 600
# how one failing test is named by unittest, pytest, go test and TAP output
_FAILURES = [re.compile(p, re.MULTILINE) for p in (
    r"^(?:FAIL|ERROR): (.+)$",
    r"^(?:FAILED|ERROR) (\S+)",
    r"^\s*--- FAIL: (\S+)",
    r"^\s*not ok \d+ - (.+?)(?: #.*)?$",
)]


def failing_tests(output):
    return {match.strip() for pattern in _FAILURES for match in pattern.findall(output)}


class Testing:
    # shortcut: this state lives in memory, rebuilding it from the Event log is ticket 06

    def __init__(self, task_id, log, sandbox, base):
        self.task_id, self.log, self.sandbox, self.base = task_id, log, sandbox, base
        self.command = None  # None until declared, "" when the repository has no tests
        self.baseline = (0, set())
        self.required = set()
        self.checks = {}  # path -> (content, command)
        self.patch = ""
        self.report = ""

    def declare_tests(self, command):
        if self.command is not None:
            raise ValueError("the tests are already declared")
        if patch_since(self.sandbox, self.base):
            raise ValueError("declare the tests before changing any file: undo your changes first")
        command = command.strip()
        if not command:
            self.command = ""
            return "noted: this repository has no tests"
        code, output = self._run_suite(command)
        self.command, self.baseline = command, (code, failing_tests(output) if code else set())
        self.log.append(self.task_id, "baseline", command=command, exit_code=code,
                        failing=sorted(self.baseline[1]))
        return f"baseline exit code {code}\n{output}"

    def _run_suite(self, command):
        """Run the tests on what is staged, then drop whatever the run itself wrote."""
        result = self.sandbox.run(command, timeout=TEST_TIMEOUT)
        git(self.sandbox, "checkout -q -- .")
        git(self.sandbox, "clean -fdq")
        return result

    def require_passing(self, test):
        self.required.add(test)
        return f"{test} must now pass"

    def write_file(self, path, content):
        if self.command is None:
            raise ValueError("call declare_tests before writing files")
        self.sandbox.write_file(path, content)
        return "written"

    def write_check_test(self, path, content, command):
        if self.command is None:
            raise ValueError("call declare_tests before writing files")
        if path not in self.checks and not self.sandbox.run(f"test -e {shlex.quote(path)}")[0]:
            raise ValueError(f"{path} already exists: a check test must be a new file")
        self.sandbox.write_file(path, content)
        self.checks[path] = (content, command)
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
        for _, command in self.checks.values():
            code, output = self.sandbox.run(command, timeout=TEST_TIMEOUT)
            if code:
                return f"check test `{command}` failed with exit code {code}:\n{output[-4000:]}"
        self.remove_check_tests()
        # taken before the tests run, so that whatever they write stays out
        self.patch = patch_since(self.sandbox, self.base)
        problem = self._judge(final_reply) if self.patch else None
        if problem:
            for path, (content, _) in self.checks.items():
                self.sandbox.write_file(path, content)
        return problem

    def _judge(self, final_reply):
        checks = "".join(f"\nTemporary check, passed then removed: `{c}`" for _, c in self.checks.values())
        if self.command is None:
            return "you changed files without declaring the tests: undo the changes, then call declare_tests"
        if not self.command:
            if not final_reply.strip():
                return "this repository has no tests: say what you verified and how"
            self.report = f"## Verification\nThe repository has no tests. {final_reply}{checks}"
            return None
        code, output = self._run_suite(self.command)
        failing = failing_tests(output) if code else set()
        base_code, base_failing = self.baseline
        # shortcut: failures are told apart by name only; output we cannot read always blocks
        only_old = code == base_code and failing and failing <= base_failing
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
        return None
