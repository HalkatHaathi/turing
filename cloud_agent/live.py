"""What the creator of a Task can do in its Sandbox from the Live view: files, a shell, the browser,
a Sandbox again after it was removed, and pushing their own Hand edits."""
import hashlib
import json
import shlex
import subprocess
import uuid
from contextlib import suppress

from . import changes, loop, repos
from .git import _diff, git, paths, restore

MAX_FILE = 400_000  # characters of one file the editor will open or save
_ACTIVE = ("queued", "running")
_INDEX = ".git/hand-index"  # staging for Hand edits only, so nothing the agent sees changes

# Runs in the Sandbox, at the Task's root. Every path is resolved there and may not leave it or enter .git.
_FILES = r"""
import hashlib, json, os, sys
op, path, limit = sys.argv[1], sys.argv[2], int(sys.argv[3])
root = os.path.realpath(".")
def done(**answer):
    print(json.dumps(answer)); raise SystemExit
target = os.path.realpath(os.path.join(root, path))
inside = os.path.relpath(target, root).split(os.sep)
if os.path.isabs(path) or inside[0] == ".." or ".git" in inside:
    done(error="that path is not part of the Task's files")
def read():
    with open(target, "rb") as f:
        return f.read(4 * limit + 1)
try:
    if op == "list":
        found = [{"name": e.name, "dir": e.is_dir()} for e in os.scandir(target) if e.name != ".git"]
        done(entries=sorted(found, key=lambda e: (not e["dir"], e["name"].lower()))[:2000])
    if op == "write":
        new = sys.argv[5]
        if not os.path.isfile(target) or hashlib.sha256(read()).hexdigest() != sys.argv[4]:
            os.remove(new)
            done(error="stale")
        with open(new, "rb") as source:
            data = source.read()
        with open(target, "wb") as f:  # in place, so that its permissions stay
            f.write(data)
        os.remove(new)
        done(version=hashlib.sha256(data).hexdigest())
    if not os.path.isfile(target):
        done(error="that is not a file")
    data = read()
    if len(data) > 4 * limit:
        done(large=True)
    try:
        text = data.decode()
    except UnicodeDecodeError:
        done(binary=True)
    if "\0" in text:
        done(binary=True)
    if len(text) > limit:
        done(large=True)
    done(content=text, version=hashlib.sha256(data).hexdigest())
except OSError as error:
    done(error=error.strerror or "that could not be done")
"""

# A shell on a pseudo-terminal. Input is one JSON object per line: {"in": text} or {"resize": [cols, rows]}.
TERMINAL = r"""
import fcntl, json, os, pty, select, signal, struct, termios
pid, shell = pty.fork()
if pid == 0:
    os.environ["TERM"] = "xterm-256color"
    os.execvp("bash", ["bash", "-i"])
waiting = b""
try:
    while True:
        ready = select.select([0, shell], [], [])[0]
        if shell in ready:
            data = os.read(shell, 65536)
            if not data:
                break
            while data:
                data = data[os.write(1, data):]
        if 0 in ready:
            more = os.read(0, 65536)
            if not more:
                break
            *lines, waiting = (waiting + more).split(b"\n")
            for line in lines:
                message = json.loads(line)
                if "resize" in message:
                    cols, rows = message["resize"]
                    fcntl.ioctl(shell, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
                data = message.get("in", "").encode()
                while data:
                    data = data[os.write(shell, data):]
except OSError:
    pass
finally:
    try:
        os.kill(pid, signal.SIGHUP)
    except OSError:
        pass
"""


class _Quiet:
    """An Event log that keeps nothing: setting up a Sandbox to look around is not part of the Task's work."""

    def append(self, *args, **kwargs):
        pass


class LiveView:
    """Mixed into the Task service."""

    def _box(self, task_id, person, use=True):
        if self.task(task_id)["creator"] != person:
            raise PermissionError("only the person who created a Task can use its Sandbox")
        with self._boxes_lock:
            box = self._boxes.get(task_id)
            if box is None:
                raise LookupError("this Task has no Sandbox in use")
            if use:
                box["last"] = self.clock()
        return box

    def _files(self, sandbox, *args):
        command = " ".join(shlex.quote(a) for a in ("python3", "-I", "-c", _FILES, args[0], args[1], str(MAX_FILE), *args[2:]))
        code, output = sandbox.run(command)
        if code:
            raise ValueError("the files could not be read")
        answer = json.loads(output.strip().splitlines()[-1])
        if "error" in answer:
            raise ValueError("the file changed since you opened it: reload it before saving"
                             if answer["error"] == "stale" else answer["error"])
        return answer

    def list_files(self, task_id, person, path=""):
        return self._files(self._box(task_id, person)["sandbox"], "list", path or ".")

    def read_file(self, task_id, person, path):
        return self._files(self._box(task_id, person)["sandbox"], "read", path)

    def save_file(self, task_id, person, path, content, version):
        """Make a Hand edit, refused if the file is no longer what the person opened."""
        if len(content) > MAX_FILE:
            raise ValueError("that file is too large to save here")
        sandbox = self._box(task_id, person)["sandbox"]
        # where git never looks: inside .git, or beside the folders of several repositories
        folder = ".git/" if len(repos.of(self.events(task_id)[0])) == 1 else "."
        scratch = f"{folder}hand-edit-{uuid.uuid4().hex}"
        sandbox.write_file(scratch, content)
        return self._files(sandbox, "write", path, version, scratch)

    def open_terminal(self, task_id, person):
        """A process running a shell in the Task's Sandbox, speaking the protocol of TERMINAL."""
        sandbox = self._box(task_id, person)["sandbox"]
        if not hasattr(sandbox, "terminal"):
            raise ValueError("this Sandbox has no terminal")
        return sandbox.terminal()

    def browser_address(self, task_id, person):
        box = self._box(task_id, person, use=False)  # the page asks every few seconds
        if "viewer" not in box:  # asking must not be what starts the browser
            return ""
        return box["sandbox"].browser("url", {})[0]

    def browser_reload(self, task_id, person):
        box = self._box(task_id, person)
        task = self.task(task_id)
        if task["status"] in _ACTIVE and task["browser"] != "person":
            raise ValueError("take over the browser first")
        box["sandbox"].browser("reload", {})

    def start_sandbox(self, task_id, person):
        """Give a Task at rest a Sandbox holding its code, without running the agent; return what to tell the person."""
        task = self.task(task_id)
        if task["creator"] != person:
            raise PermissionError("only the person who created a Task can start its Sandbox")
        if task["kind"] == "ask":
            raise ValueError("a question has no Sandbox")
        if task["status"] in _ACTIVE:
            raise ValueError("this Task is working: its Sandbox is on the way")
        if not self.keep:
            raise ValueError("this service keeps no Sandboxes")
        with self._boxes_lock:
            if task_id in self._boxes or task_id in self._opening:
                return []
            self._opening.add(task_id)
        try:
            manager = self.new_sandbox()
            sandbox = manager.__enter__()
            born = self.clock()
            box = {"manager": manager, "sandbox": sandbox, "born": born, "last": born, "working": False}
            try:
                notes = self._fill(task_id, task["status"], box)
                with self._boxes_lock:
                    if task_id in self._boxes or self.task(task_id)["status"] in _ACTIVE:
                        raise ValueError("this Task started working meanwhile")
                    box["last"] = self.clock()
                    self._boxes[task_id] = box
            except BaseException:
                manager.__exit__(None, None, None)
                raise
            return notes
        finally:
            with self._boxes_lock:
                self._opening.discard(task_id)

    def _fill(self, task_id, status, box):
        """Put each repository's latest code (ADR 0007) and unpushed changes into a new Sandbox."""
        events, notes = self.events(task_id), []
        primary = events[0]["repo"]
        for repo, folder in repos.of(events[0]):
            branch, state, direct = None, None, self._direct(events, repo)
            if direct:
                branch = direct if self._has_pr(events, repo) else None
            elif self._has_pr(events, repo) and hasattr(self.github, "pull_request_info"):
                state = self._gh(task_id).pull_request_info(repo, self._branch(task_id, repo, events))["state"]
                branch = self._branch(task_id, repo, events) if state == "open" else None
            start_at = {"base": direct} if direct else {} if branch else self._from(events, repo)
            with self._gh(task_id).checkout(repo, None if direct else branch, **start_at) as source:
                box["sandbox"].upload(source, into=folder) if folder else box["sandbox"].upload(source)
            sandbox = repos.Folder(box["sandbox"], folder) if folder else box["sandbox"]
            start = git(sandbox, "rev-parse HEAD").strip()
            try:
                self._set_up(task_id, sandbox, _Quiet())
            except RuntimeError as error:
                notes.append(str(error))
            git(sandbox, "add -A")
            base = git(sandbox, "write-tree").strip()
            mine = [e for e in events if e.get("repo", primary) == repo]
            if branch:  # the branch holds everything up to the last delivery
                last = max((i for i, e in enumerate(mine) if e["type"] in ("pr_opened", "hand_edits_pushed")
                            or (e["type"] == "finished" and e.get("pull_request"))), default=-1)
                mine = mine[last + 1:]
            saved = [e["patch"] for e in mine if e["type"] in ("changes", "checkpoint")]
            if saved and saved[-1] and state != "merged":
                try:
                    restore(sandbox, saved[-1])
                except loop.NeedsPerson:
                    notes.append(f"{repo}: the saved changes no longer apply to its latest code, so they are not here")
            if branch and status == "pull_request_opened":
                self._remember(task_id, box, repo, folder, sandbox, branch, base, paths(sandbox, f"{start} {base}"), head=start)
        return notes

    def _head_of(self, task_id, repo, branch):
        with self._gh(task_id).checkout(repo, base=branch) as clone:
            return _host_git(clone, "rev-parse", "HEAD").strip()

    def _remember(self, task_id, box, repo, folder, sandbox, branch, base, setup, head=None):
        """Note how things stand, so that what changes from now on can be told apart as Hand edits."""
        box.setdefault("rest", {})[repo] = {
            "folder": folder, "branch": branch, "head": head or self._head_of(task_id, repo, branch), "base": base,
            "tree": _tree(sandbox), "setup": setup}

    def _rest(self, task_id):
        """A Task that has just delivered its pull requests, with its Sandbox kept."""
        with self._boxes_lock:
            box = self._boxes.get(task_id)
        if box is None:
            return
        events = self.events(task_id)
        for repo, folder in repos.of(events[0]):
            ready = [e for e in events if e["type"] == "sandbox_ready" and e.get("repo", events[0]["repo"]) == repo]
            if not ready or not self._has_pr(events, repo):
                continue
            sandbox = repos.Folder(box["sandbox"], folder) if folder else box["sandbox"]
            with suppress(Exception):  # without it the Hand edits cannot be pushed; the Task itself is done
                self._remember(task_id, box, repo, folder, sandbox, self._branch(task_id, repo, events), ready[-1]["base"],
                               paths(sandbox, f"{ready[-1]['commit']} {ready[-1]['base']}"))

    def hand_edits(self, task_id, person):
        """{repos: [{repo, patch}], version}: what the creator changed since the pull request was last pushed."""
        box = self._box(task_id, person)
        found = []
        if self.task(task_id)["status"] == "pull_request_opened":
            if not box.get("rest"):
                raise ValueError("this Sandbox cannot tell your edits apart from the agent's work")
            for repo, rest in box.get("rest", {}).items():
                sandbox = repos.Folder(box["sandbox"], rest["folder"]) if rest["folder"] else box["sandbox"]
                _stage(sandbox)
                patch = _diff(sandbox, rest["tree"], _INDEX)
                if patch:
                    found.append({"repo": repo, "patch": patch})
        text = json.dumps(found).encode()
        return {"repos": found, "version": hashlib.sha256(text).hexdigest() if found else ""}

    def _save_whole(self, task_id, repo, branch):
        """Save everything the pull request now holds, as the Task's changes."""
        events = self.events(task_id)
        primary = events[0]["repo"]
        mine = [e for e in events if e.get("repo", primary) == repo]
        renewed = max((i for i, e in enumerate(mine) if e["type"] == "renewed"), default=-1)
        first = next(e["commit"] for e in mine[renewed + 1:] if e["type"] == "sandbox_ready")
        with self._gh(task_id).checkout(repo, base=branch) as clone:
            patch = _host_git(clone, "diff", "--no-renames", "--binary", "--no-ext-diff", "--no-textconv",
                              "--no-color", "--src-prefix=a/", "--dst-prefix=b/", first, "HEAD")
        self.log.append(task_id, "changes", repo=repo, patch=patch)

    def push_hand_edits(self, task_id, person, version):
        """Add the Hand edits the creator has seen to the pull request, one commit per repository."""
        self._box(task_id, person)  # refuses anyone else before anything is marked
        with self._boxes_lock:
            if task_id in self._pushing:
                raise ValueError("these changes are being pushed already")
            self._pushing.add(task_id)  # a follow-up or resume waits: it would remove the Sandbox
        try:
            self._push(task_id, person, version)
        finally:
            with self._boxes_lock:
                self._pushing.discard(task_id)

    def _push(self, task_id, person, version):
        edits = self.hand_edits(task_id, person)
        if not edits["repos"] or edits["version"] != version:
            raise ValueError("the changes are no longer what you saw: look again")
        box = self._box(task_id, person)
        for edit in edits["repos"]:  # everything is checked before anything is pushed
            repo, rest = edit["repo"], box["rest"][edit["repo"]]
            touched = set(changes.by_file(edit["patch"])) & rest["setup"]
            if touched:
                raise ValueError(f"the setup script also changes {', '.join(sorted(touched))}: push that elsewhere")
            if not self._direct(self.events(task_id), repo) and hasattr(self.github, "pull_request_info") \
                    and self._gh(task_id).pull_request_info(repo, rest["branch"])["state"] != "open":
                raise ValueError(f"the pull request of {repo} is no longer open")
            if self._head_of(task_id, repo, rest["branch"]) != rest["head"]:
                raise ValueError(f"the pull request branch of {repo} moved since this Sandbox was made")
        for edit in edits["repos"]:
            repo, rest = edit["repo"], box["rest"][edit["repo"]]
            sandbox = repos.Folder(box["sandbox"], rest["folder"]) if rest["folder"] else box["sandbox"]
            github = self._gh(task_id)
            send = github.commit_to if self._direct(self.events(task_id), repo) else github.push
            send(repo, rest["branch"], commit=rest["head"], patch=edit["patch"],
                             message=f"Hand edits by {person}\n\nNot tested by the agent.")
            self._remember(task_id, box, repo, rest["folder"], sandbox, rest["branch"], rest["base"], rest["setup"])
            with suppress(Exception):  # it is pushed; only the Changes Pane would be behind
                self._save_whole(task_id, repo, rest["branch"])
            added, removed = changes.size(edit["patch"])
            self.log.append(task_id, "hand_edits_pushed", repo=repo, added=added, removed=removed)


def _host_git(clone, *args):
    return subprocess.run(["git", "-C", clone, *args], check=True,
                          capture_output=True).stdout.decode("utf-8", "surrogateescape")


def _stage(sandbox):
    code, output = sandbox.run(f"cp -p .git/index {_INDEX}")
    if code:
        raise ValueError(f"the changes could not be read: {output[-300:]}")
    git(sandbox, "add -A", _INDEX)


def _tree(sandbox):
    _stage(sandbox)
    return git(sandbox, "write-tree", _INDEX).strip()
