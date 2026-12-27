"""The testing rules, enforced by the Host: the agent saying it is done is only a claim."""
import posixpath
import re
import shlex

from . import guards
from .changes import summarize
from .git import git, patch_since, restore, snapshot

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
        self.saved = ""  # the changes as of the last Checkpoint
        self.outdated = False  # the baseline was measured before the branch took its present shape

    def changed(self, before):
        """The files whose changes differ between an earlier Checkpoint and now."""
        return summarize(before, self.saved)

    def existing_paths(self):
        """The paths that were in the repository before the agent began (after setup)."""
        output = git(self.sandbox, f"ls-tree -r -z --name-only {self.base}")
        return {name for name in re.split(r"[\0\n]", output) if name}

    def recall(self, events):
        """Take over what an earlier attempt established, from the Event log."""
        delivered = False
        for event in events:
            if event["type"] == "followup":
                self.outdated = True
                if delivered:  # carrying on unfinished work keeps what it had to make pass
                    self.required = set()
            elif event["type"] == "baseline":
                self.outdated = False
                self.command, self.from_repository = event["command"], event["from_repository"]
                self.baseline = (event["exit_code"], set(event["failing"]))
            elif event["type"] == "no_tests":
                self.command = ""
            elif event["type"] == "required":
                self.required.add(event["test"])
            elif event["type"] == "check_test":
                self.checks[event["path"]] = event["command"]
            elif event["type"] == "checkpoint":
                self.saved = event["patch"]
            elif event["type"] == "dropped" or (event["type"] == "finished" and event.get("pull_request")):
                self.saved, self.checks = "", {}  # on the branch now, or given up
                delivered = delivered or event["type"] == "finished"

    def measure_again(self):
        """A follow-up is judged against the branch as it stands before its first change."""
        if self.outdated and self.command:
            self._baseline(self.command, self.from_repository)
            self.outdated = False

    def restore_changes(self):
        if self.saved:
            restore(self.sandbox, self.saved)

    def drop_changes(self):
        self.saved, self.checks = "", {}
        self.log.append(self.task_id, "dropped")

    def declared(self):
        if not self.command:
            return "noted: this repository has no tests"
        code, failing = self.baseline
        return f"baseline exit code {code}, failing: {', '.join(sorted(failing)) or 'none named'}"

    def checkpoint(self):
        # shortcut: every changing step stores the whole patch; store differences if the log grows too big
        patch = snapshot(self.sandbox, self.base, self.checks)
        if patch != self.saved:
            self.log.append(self.task_id, "checkpoint", patch=patch)
            self.saved = patch

    def revert(self, path):
        """Put one file back as it was before the agent began, or remove it if it is new."""
        quoted = shlex.quote(path)
        if self.sandbox.run(f"git cat-file -e {shlex.quote(f'{self.base}:{path}')}")[0]:
            self.sandbox.run(f"rm -rf -- {quoted}")
        else:
            git(self.sandbox, f"--literal-pathspecs checkout {self.base} -- {quoted}")
        self.checks.pop(posixpath.normpath(path), None)  # a rejected check test is gone: nothing to run
        self.checkpoint()

    def rerun(self):
        """Run the tests on what the branch holds now: (exit code, output), or None without tests."""
        if not self.command:
            return None
        git(self.sandbox, "add -A")
        return self._run_staged(self.command)

    def use_repository_script(self):
        """A test script committed by the repository owner wins over anything the agent says."""
        if self.command is not None or self.sandbox.run(f"git cat-file -e {self.start}:{TEST_SCRIPT}")[0]:
            return
        self._baseline(f"bash {TEST_SCRIPT}", from_repository=True)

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
            self.log.append(self.task_id, "no_tests")
            return "noted: this repository has no tests"
        return self._baseline(command)

    def _baseline(self, command, from_repository=False):
        code, output = self._run_staged(command)
        self.command, self.baseline = command, (code, failing_tests(output) if code else set())
        self.from_repository = from_repository
        self.log.append(self.task_id, "baseline", command=command, exit_code=code,
                        failing=sorted(self.baseline[1]), from_repository=from_repository)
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
        self.log.append(self.task_id, "required", test=test)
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
        self.log.append(self.task_id, "check_test", path=path, command=command)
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
