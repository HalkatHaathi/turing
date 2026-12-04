import uuid

from . import loop
from .events import EventLog

SETUP_SCRIPT = ".cloud-agent/setup.sh"
SETUP_TIMEOUT = 600
GIT_TIMEOUT = 600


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

    def events(self, task_id):
        return self.log.read(task_id)

    def task(self, task_id):
        events = self.events(task_id)
        if not events:
            raise KeyError(f"no Task {task_id}")
        task = {"status": "running", "reason": None, "pull_request": None}
        for event in events:
            if event["type"] == "finished":
                task.update({k: v for k, v in event.items() if k != "type"})
        return task

    def _work(self, task_id, repo, request):
        with self.new_sandbox() as sandbox:
            with self.github.checkout(repo) as source:
                sandbox.upload(source)
            start = _git(sandbox, "rev-parse HEAD").strip()
            self._set_up(task_id, sandbox)
            _git(sandbox, "add -A")
            base = _git(sandbox, "write-tree").strip()
            self.log.append(task_id, "sandbox_ready", base=base)
            final_reply = loop.run(task_id, self.log, self.provider, sandbox)
            _git(sandbox, "add -A")
            # diff against the tree left by setup, so commits made by the agent are included
            patch = _git(sandbox, f"diff --cached --binary --no-ext-diff --no-textconv {base}")
            if not patch:
                self.log.append(task_id, "finished", status="no_changes",
                                reason=final_reply or "the agent made no changes")
                return
            # shortcut: changes are saved only once the loop ends, per-step Checkpoints are ticket 06
            self.log.append(task_id, "changes", patch=patch)
            # a patch touching what setup changed would not apply to the repository
            clash = _paths(sandbox, f"{start} {base}") & _paths(sandbox, base)
            if clash:
                raise RuntimeError("no pull request: the agent changed files that the setup script "
                                   f"also changed: {', '.join(sorted(clash))}")
            url = self.github.open_pull_request(
                repo, branch=f"agent/{task_id}", title=request.strip().split("\n")[0][:72],
                body=final_reply, patch=patch)
            self.log.append(task_id, "finished", status="pull_request_opened", pull_request=url)

    def _set_up(self, task_id, sandbox):
        if sandbox.run(f"test -f {SETUP_SCRIPT}")[0]:
            return
        code, output = sandbox.run(f"bash {SETUP_SCRIPT}", timeout=SETUP_TIMEOUT)
        output = output[-4000:]
        self.log.append(task_id, "setup", exit_code=code, output=output)
        if code:
            raise RuntimeError(f"{SETUP_SCRIPT} failed with exit code {code}:\n{output}")


def _paths(sandbox, revisions):
    """Files that differ between two trees, or between one tree and what is staged."""
    cached = "--cached " if " " not in revisions else ""
    output = _git(sandbox, f"diff {cached}--name-only --no-renames -z {revisions}")
    return set(filter(None, output.split("\0")))


def _git(sandbox, args):
    # stderr is dropped so that git's warnings never become part of a patch
    code, output = sandbox.run(f"git {args} 2>/dev/null", timeout=GIT_TIMEOUT)
    if code:
        raise RuntimeError(f"`git {args}` failed in the sandbox with exit code {code}")
    return output
