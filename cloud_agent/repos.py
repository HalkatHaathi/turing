"""A Task's repositories: the folders they are put in, and the routing of the agent's tools between them."""
import posixpath
import shlex

from .changes import summarize

MAX_REPOS = 5


def plan(repo, attach):
    """[(repository, folder)], primary first; a lone repository stays at the root (folder "")."""
    names = [repo, *attach]
    if len(names) > MAX_REPOS:
        raise ValueError(f"at most {MAX_REPOS} repositories in one Task")
    if len(set(names)) < len(names):
        raise ValueError("a repository cannot be named twice")
    folders = [name.rstrip("/").rsplit("/", 1)[-1] for name in names]
    clash = {f for f in folders if folders.count(f) > 1}
    if clash:
        raise ValueError(f"two repositories with the same name ({', '.join(sorted(clash))}): their folders would clash")
    return [(name, folder if attach else "") for name, folder in zip(names, folders)]


def of(submitted):
    return plan(submitted["repo"], submitted.get("attach") or [])


class Folder:
    """A Sandbox seen from inside one folder of it, so that everything written for one repository works in many."""

    def __init__(self, sandbox, name):
        self.sandbox, self.name = sandbox, name
        self.root = getattr(sandbox, "root", None) and sandbox.root / name

    def run(self, command, *args, **kwargs):
        return self.sandbox.run(f"cd {shlex.quote(self.name)} || exit 1\n{command}", *args, **kwargs)

    def read_file(self, path):
        return self.sandbox.read_file(posixpath.join(self.name, path))

    def write_file(self, path, content):
        return self.sandbox.write_file(posixpath.join(self.name, path), content)

    def __getattr__(self, name):
        return getattr(self.sandbox, name)


class Tagged:
    """The Event log, with the repository added to everything written for one of several."""

    def __init__(self, log, repo):
        self.log, self.repo = log, repo

    def append(self, task_id, type, **data):
        self.log.append(task_id, type, repo=self.repo, **data)

    def read(self, task_id):
        return self.log.read(task_id)


class Part:
    def __init__(self, repo, folder, box, start, base, testing):
        self.repo, self.folder, self.box, self.start, self.base, self.testing = repo, folder, box, start, base, testing


def events_of(events, repo):
    """What one repository's Testing is to remember: its own events, and the Task-wide follow-ups."""
    mine = []
    for event in events:
        if event["type"] == "followup":
            mine.append(event)
        elif event.get("repo") == repo:
            mine.append({**event, "type": "finished"} if event["type"] == "pr_opened" else event)
    return mine


def in_folder(events, folder):
    """The review events of one folder, with its paths as the repository itself knows them."""
    prefix = f"{folder}/"
    out = []
    for event in events:
        if event["type"] == "change":
            files = [{**f, "path": f["path"][len(prefix):]} for f in event["files"] if f["path"].startswith(prefix)]
            out.append({**event, "files": files})
        elif event["type"] == "review" and event["path"].startswith(prefix):
            out.append({**event, "path": event["path"][len(prefix):]})
        elif event["type"] not in ("review",):
            out.append(event)
    return out


class MultiTesting:
    """The agent's Testing tools over several repositories: a path or a `repo` argument says which."""

    def __init__(self, parts):
        self.parts = parts
        self._judged = {}  # repo -> the patch that passed

    def _named(self, name):
        for part in self.parts:
            if name in (part.repo, part.folder):
                return part
        raise ValueError(f"say which repository, by one of its folders: {', '.join(p.folder for p in self.parts)}")

    def _in(self, path):
        first, _, rest = posixpath.normpath(path).partition("/")
        for part in self.parts:
            if part.folder == first and rest:
                return part, rest
        raise ValueError(f"{path} is in no repository: start it with a folder, "
                         f"one of {', '.join(p.folder for p in self.parts)}")

    def existing_paths(self):
        return {f"{p.folder}/{path}" for p in self.parts for path in p.testing.existing_paths()}

    @property
    def saved(self):
        return {p.repo: p.testing.saved for p in self.parts}

    def checkpoint(self):
        for part in self.parts:
            part.testing.checkpoint()

    def changed(self, before):
        return [{**f, "path": f"{p.folder}/{f['path']}"} for p in self.parts
                for f in summarize(before.get(p.repo, ""), p.testing.saved)]

    def write_file(self, path, content):
        part, rest = self._in(path)
        return part.testing.write_file(rest, content)

    def write_check_test(self, path, content, command):
        part, rest = self._in(path)
        return part.testing.write_check_test(rest, content, command)

    def declare_tests(self, command, repo=None):
        part = self._named(repo)
        return part.testing.declare_tests(command)

    def require_passing(self, test, repo=None):
        return self._named(repo).testing.require_passing(test)

    def revert(self, path):
        part, rest = self._in(path)
        part.testing.revert(rest)

    def rerun(self):
        results = [(p, p.testing.rerun()) for p in self.parts]
        results = [(p, r) for p, r in results if r is not None]
        if not results:
            return None
        return max(r[0] for _, r in results), "".join(f"[{p.folder}]\n{r[1]}\n" for p, r in results)

    def verify(self, final_reply):
        from .git import patch_since  # git imports the loop, which imports this module
        for part in self.parts:
            now = patch_since(part.box, part.base)
            if self._judged.get(part.repo) == now and now:
                continue  # judged already, and untouched since
            problem = part.testing.verify(final_reply)
            if problem:
                return f"[{part.folder}] {problem}"
            self._judged[part.repo] = part.testing.patch
        return None

    def remove_check_tests(self):
        for part in self.parts:
            part.testing.remove_check_tests()
