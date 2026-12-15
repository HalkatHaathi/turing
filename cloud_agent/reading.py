"""What a Question reads: the Host's own copy of each repository, through Git only (ADR 0013).

Nothing is checked out or run, and a symbolic link reads as the text of its target, never as what it points to.
"""
import os
import posixpath
import subprocess

MAX_BYTES = 1_000_000
# none of the Host owner's git settings apply
_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "HOME": os.devnull}


def _git(path, *args, ok=(0,)):
    done = subprocess.run(["git", "-C", str(path), "--literal-pathspecs", *args], capture_output=True, timeout=60,
                          env={"PATH": os.environ["PATH"], **_ENV})
    if done.returncode not in ok:
        raise ValueError(done.stderr.decode(errors="replace").strip()[-500:])
    return done.stdout


class Reader:
    """Stands where a Sandbox does in the Agent loop, for reading only.

    parts is [(folder, path of the copy, commit)]; the folder is "" when there is one repository.
    """

    def __init__(self, parts):
        self.parts = parts

    def _part(self, path):
        path = posixpath.normpath(path or ".").removeprefix("./").strip("/")
        path = "" if path == "." else path
        for folder, copy, commit in self.parts:
            if not folder:
                return folder, copy, commit, path
            if path == folder or path.startswith(folder + "/"):
                return folder, copy, commit, path[len(folder) + 1:]
        raise ValueError(f"start the path with a repository's folder: {', '.join(f for f, _, _ in self.parts)}")

    def read_file(self, path):
        _, copy, commit, inside = self._part(path)
        name = f"{commit}:{inside}"
        if int(_git(copy, "cat-file", "-s", name)) > MAX_BYTES:
            raise ValueError(f"{path} is over {MAX_BYTES} bytes")
        return _git(copy, "cat-file", "blob", name).decode()

    def list_files(self, path):
        if self.parts[0][0] and not path.strip("./"):
            return "\n".join(folder + "/" for folder, _, _ in self.parts)
        _, copy, commit, inside = self._part(path)
        out = _git(copy, "ls-tree", "-z", f"{commit}:{inside}").decode(errors="replace")
        entries = [entry.split("\t", 1) for entry in out.split("\0") if entry]
        return "\n".join(sorted(name + "/" * (" tree " in kind) for kind, name in entries))

    def search_code(self, pattern):
        found = []
        for folder, copy, commit in self.parts:
            out = _git(copy, "grep", "-n", "-I", "-i", "-E", "-e", pattern, commit, ok=(0, 1)).decode(errors="replace")
            prefix = folder + "/" if folder else ""
            found += [prefix + line.removeprefix(commit + ":") for line in out.splitlines()]
        return "\n".join(found) or "no matches"


def graph(path, refs):
    """The commits of these refs as `git log --graph` lays them out: [{graph, sha, refs, subject, author, when}].

    A line that only joins or splits lanes has an empty sha."""
    out = _git(path, "log", "--graph", "--date-order", "-n", "150", "--decorate=short",
               "--format=%x00%h%x00%D%x00%s%x00%an%x00%cr", *refs, "--").decode(errors="replace")
    lines = []
    for line in out.splitlines():
        drawn, *fields = line.split("\0")
        sha, names, subject, author, when = fields or ("", "", "", "", "")
        lines.append({"graph": drawn.rstrip(), "sha": sha, "subject": subject, "author": author, "when": when,
                      "refs": [n.removeprefix("HEAD -> ") for n in names.split(", ") if n and n not in ("HEAD", "grafted")]})
    return lines


class NoTesting:
    """A Question has nothing to test and no changes to save."""

    saved, existing_paths, command = "", frozenset(), None

    def checkpoint(self):
        pass
