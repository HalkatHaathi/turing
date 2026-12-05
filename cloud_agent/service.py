import textwrap
import uuid
from contextlib import suppress

from . import loop
from .events import EventLog
from .git import git, patch_since, paths
from .testing import Testing

SETUP_SCRIPT = ".cloud-agent/setup.sh"
SETUP_TIMEOUT = 600


class TaskService:
    """The one public way to submit Tasks and see what happened to them."""

    def __init__(self, db_path, provider, new_sandbox, github):
        self.log = EventLog(db_path)
        self.provider = provider
        self.new_sandbox = new_sandbox
        self.github = github

    def submit(self, repo, request):
        """Run a Task to its end and return its id. Failures are recorded, not raised."""
        task_id = uuid.uuid4().hex[:12]
        self.log.append(task_id, "submitted", repo=repo, request=request)
        try:
            self._work(task_id, repo, request)
        except Exception as error:
            self.log.append(task_id, "finished", status="failed", reason=f"{type(error).__name__}: {error}")
        return task_id

    def open_draft(self, task_id):
        """Open a draft pull request from the saved work of a Task that could not finish."""
        task = self.task(task_id)
        if not task["draft_available"]:
            raise ValueError(f"Task {task_id} has no saved work to open as a draft")
        events = self.events(task_id)
        submitted = events[0]
        patch = [e for e in events if e["type"] == "changes"][-1]["patch"]
        commit = [e for e in events if e["type"] == "sandbox_ready"][-1]["commit"]
        url = self._open(task_id, submitted["repo"], commit, submitted["request"],
                         f"Unfinished work.\n\n{task['reason']}", patch, draft=True)
        self.log.append(task_id, "finished", status="draft_opened", pull_request=url, draft_available=False)
        return url

    def events(self, task_id):
        return self.log.read(task_id)

    def task(self, task_id):
        events = self.events(task_id)
        if not events:
            raise KeyError(f"no Task {task_id}")
        task = {"status": "running", "reason": None, "pull_request": None, "draft_available": False}
        for event in events:
            if event["type"] == "finished":
                task.update({k: v for k, v in event.items() if k != "type"})
        return task

    def _work(self, task_id, repo, request):
        with self.new_sandbox() as sandbox:
            with self.github.checkout(repo) as source:
                sandbox.upload(source)
            start = git(sandbox, "rev-parse HEAD").strip()
            self._set_up(task_id, sandbox)
            git(sandbox, "add -A")
            base = git(sandbox, "write-tree").strip()
            self.log.append(task_id, "sandbox_ready", base=base, commit=start)
            testing = Testing(task_id, self.log, sandbox, base, start)
            testing.use_repository_script()
            def save_work():
                testing.remove_check_tests()
                return self._save(task_id, sandbox, start, base, patch_since(sandbox, base))

            try:
                final_reply = loop.run(task_id, self.log, self.provider, sandbox, testing)
            except loop.Unfinished as unfinished:
                saved = save_work()
                self.log.append(task_id, "finished", status="unfinished", reason=str(unfinished),
                                draft_available=saved)
                return
            except Exception:
                with suppress(Exception):  # keep what we can, but report the original failure
                    save_work()
                raise
            if not testing.patch:
                self.log.append(task_id, "finished", status="no_changes",
                                reason=final_reply or "the agent made no changes")
                return
            if not self._save(task_id, sandbox, start, base, testing.patch):
                raise RuntimeError("no pull request: the agent changed files that the setup script also changed: "
                                   + ", ".join(sorted(_clash(sandbox, start, base))))
            try:
                url = self._open(task_id, repo, start, request, f"{final_reply}\n\n{testing.report}", testing.patch)
            except Exception as error:  # the work is saved, so it can be offered again
                self.log.append(task_id, "finished", status="failed", reason=f"{type(error).__name__}: {error}",
                                draft_available=True)
                return
            self.log.append(task_id, "finished", status="pull_request_opened", pull_request=url)

    def _save(self, task_id, sandbox, start, base, patch):
        """Keep the changes in the Event log; say whether they can become a pull request."""
        if not patch:
            return False
        # shortcut: changes are saved only once the loop ends, per-step Checkpoints are ticket 06
        self.log.append(task_id, "changes", patch=patch)
        # a patch touching what setup changed would not apply to the repository
        return not _clash(sandbox, start, base)

    def _open(self, task_id, repo, commit, request, body, patch, draft=False):
        return self.github.open_pull_request(
            repo, branch=f"agent/{task_id}", commit=commit, title=_title(request), body=body, patch=patch,
            draft=draft)

    def _set_up(self, task_id, sandbox):
        if sandbox.run(f"test -f {SETUP_SCRIPT}")[0]:
            return
        code, output = sandbox.run(f"bash {SETUP_SCRIPT}", timeout=SETUP_TIMEOUT)
        output = output[-4000:]
        self.log.append(task_id, "setup", exit_code=code, output=output)
        if code:
            raise RuntimeError(f"{SETUP_SCRIPT} failed with exit code {code}:\n{output}")


def _title(request):
    line = request.strip().split("\n")[0] or "Agent task"
    short = textwrap.shorten(line, 72, placeholder="…")
    return line[:71] + "…" if short == "…" else short  # a first word too long to keep whole


def _clash(sandbox, start, base):
    # staged now means everything changed since base, because _save follows patch_since
    return paths(sandbox, f"{start} {base}") & paths(sandbox, base)
