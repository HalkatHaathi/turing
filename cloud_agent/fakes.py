"""Stand-ins for the three external systems: Provider, Sandbox and GitHub."""
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import weakref
import zlib
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager
from pathlib import Path

from . import reading
from .live import TERMINAL

COMMAND_TIMEOUT = 120


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, messages, tools):
        reply = next(self.replies)
        if callable(reply):  # a fault staged by the test
            reply = reply()
        if isinstance(reply, BaseException):
            raise reply
        return reply


class LocalSandbox:
    """A temporary directory, NOT isolation: commands run on this machine.

    Only for scripted replies you wrote or read yourself. A real model needs the Docker Sandbox.
    """

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve() / "repo"
        self.root.mkdir()
        return self

    def __exit__(self, *exc):
        for server in getattr(self, "_servers", []):
            server.shutdown()
            server.server_close()
        self._tmp.cleanup()

    def editor(self):
        """A stand-in for the editor: (port on this machine, headers that get a request admitted)."""
        port, headers = self._stand_in()
        return port, headers

    def viewer(self):
        """A stand-in for the browser's viewer: (port, headers, the query that carries its password)."""
        port, headers = self._stand_in()
        return port, headers, "password=secret"

    def terminal(self):
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root.parent), "PS1": "$ "}
        return subprocess.Popen([sys.executable, "-I", "-u", "-c", TERMINAL], cwd=self.root, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def browser(self, action, args):
        """A stand-in for the browser: (text, picture or None)."""
        if action == "screenshot":
            return "screenshot taken", base64.b64encode(b"JPEG").decode()
        if action == "text":
            return "Page text: hello from the page", None
        if action == "url":
            return "http://fake.test/", None
        return f"{action} {json.dumps(args, sort_keys=True)}", None

    def _stand_in(self):
        secret = secrets.token_hex(16)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers.get("X-Editor-Secret") != secret:
                    self.send_response(403)
                    self.send_header("Content-Length", "0")
                    return self.end_headers()
                if self.headers.get("Upgrade", "").lower() == "websocket":  # then echoes whatever comes
                    self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                                     b"Connection: Upgrade\r\n\r\n")
                    self.wfile.flush()
                    while data := self.connection.recv(4096):
                        self.connection.sendall(data)
                    return
                body = f"editor {self.path} origin={self.headers.get('Origin')} host={self.headers.get('Host')}".encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.__dict__.setdefault("_servers", []).append(server)
        return server.server_port, {"X-Editor-Secret": secret}

    def upload(self, source, into=""):
        target = self.root / into
        target.mkdir(parents=True, exist_ok=True)
        subprocess.run(["cp", "-R", f"{source}/.", str(target)], check=True)

    def read_file(self, path):
        return self._inside(path).read_bytes().decode()  # bytes keep line endings as they are

    def write_file(self, path, content):
        target = self._inside(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8", "surrogateescape"))

    def run(self, command, timeout=COMMAND_TIMEOUT):
        # a bare environment keeps keys in this process's environment away from commands
        env = {"PATH": os.environ["PATH"], "HOME": str(self.root.parent), "PYTHONDONTWRITEBYTECODE": "1"}
        # output goes to a file, not a pipe, so a background process cannot stall the command
        with tempfile.TemporaryFile() as captured:
            process = subprocess.Popen(
                command, shell=True, cwd=self.root, env=env, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=captured, stderr=subprocess.STDOUT)
            note = b""
            try:
                process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    process.kill()
                process.wait()
                note = f"\nkilled after {timeout} seconds".encode()
            captured.seek(0)
            # surrogateescape keeps non-UTF-8 bytes in a patch intact
            return process.returncode, (captured.read() + note).decode("utf-8", "surrogateescape")

    def _inside(self, path):
        target = (self.root / path).resolve()
        if self.root not in target.parents:
            raise ValueError(f"{path} is outside the repository")
        return target


class RecordingGitHub:
    """Clones local git repositories and records pull requests without opening them.

    Their branches live in a scratch copy for as long as this object does.
    """

    def __init__(self):
        self.pull_requests, self.pushes = [], []
        self.states = {}  # (repository, branch) -> "open", "merged" or "closed", where a test says so
        self.comment_list = {}  # (repository, branch) -> comments as GitHub reports them
        self.private = set()  # repositories that are private
        self.human_commits = {}  # (repository, branch) -> commits of people on its ended pull request
        self.moves = []  # callables, each run the next time a repository's head is asked for: others pushing
        self.refuse_open = {}  # repository -> errors to raise, one for each of its next pull requests
        self.refused = set()  # repositories the person's token is pretended not to read
        self._remotes = {}  # repo -> scratch bare repository holding the branches

    def pull_request_info(self, repo, branch):
        """{state, private, comments} for the pull request of a branch; state is None where there is none."""
        known = any(p["repo"] == repo and p["branch"] == branch for p in self.pull_requests)
        state = self.states.get((repo, branch), "open" if known else None)
        return {"state": state, "private": repo in self.private, "comments": self.comment_list.get((repo, branch), [])}

    def pull_request_state(self, repo, branch):
        """{state, human_commits}: a test says how many commits other than the agent's a merged one has."""
        state = self.pull_request_info(repo, branch)["state"]
        return {"state": state, "human_commits": self.human_commits.get((repo, branch), 0) if state != "open" else 0}

    def head(self, repo, branch=None):
        if self.moves:
            self.moves.pop(0)()
        return _git("rev-parse", "--verify", f"refs/heads/{branch}" if branch else "HEAD", cwd=self._with(repo, branch))

    def _with(self, repo, branch):
        """Where the branch is: pushed ones live in the scratch copy, the rest in the repository."""
        there = self._remotes.get(repo)
        if branch and there and _git("branch", "--list", branch, cwd=there):
            if not _git("branch", "--list", branch, cwd=repo):
                return there
        return repo

    def repositories(self, query=""):
        return []

    def readable(self, repo):
        return repo not in self.refused

    def branches(self, repo):
        default = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo)
        names = set()
        for where in (repo, self._remotes.get(repo, repo)):
            names |= set(_git("for-each-ref", "--format=%(refname:short)", "refs/heads", cwd=where).split())
        return {"default": default, "branches": sorted(names - {default, "upstream-head"})}

    def graph(self, repo, branches):
        default = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo)
        where = self._remotes.get(repo, repo)
        if where != repo:
            _git("fetch", "-q", os.path.abspath(repo), "+refs/heads/*:refs/heads/*", cwd=where)
        refs = _git("for-each-ref", "--format=%(refname)", "refs/heads", cwd=where).split()
        return {"default": default,
                "lines": reading.graph(where, [r for r in refs if r != "refs/heads/upstream-head"])}

    def copy(self, repo, branch=None):
        """A local repository is its own up-to-date copy."""
        if branch and self._with(repo, branch) != repo:  # bring a pushed branch's commits where a clone finds them
            _git("fetch", "-q", self._with(repo, branch), branch, cwd=repo)
        return {"path": repo, "commit": _git("rev-parse", "HEAD", cwd=repo),
                "branch": _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo), "stale": None}

    def as_(self, login):
        return self  # a local repository has no owner to act as

    def unreachable(self, repos):
        return [repo for repo in repos if repo in self.refused]

    @contextmanager
    def checkout(self, repo, branch=None, base=None):
        if branch and repo not in self._remotes:
            raise ValueError("a recorded pull request cannot be followed up after a restart")
        with tempfile.TemporaryDirectory() as tmp:
            source = self._remotes[repo] if branch else self._with(repo, base)
            only = ["--branch", branch or base] if branch or base else []
            _git("clone", "-q", "--no-hardlinks", *only, "--", source, tmp)
            yield tmp

    def open_pull_request(self, repo, branch, commit, title, body, patch, draft=False, base=None, merged=None):
        if self.refuse_open.get(repo):
            raise self.refuse_open[repo].pop(0)
        url = f"fake://pull/{repo.rsplit('/', 1)[-1]}/{branch}"
        self._commit(repo, branch, commit, title, patch, base, merged)
        # as GitHub does, opening again for a branch already holding a pull request updates that one
        self.pull_requests[:] = [p for p in self.pull_requests if not (p["repo"] == repo and p["branch"] == branch)]
        self.pull_requests.append(
            {"url": url, "repo": repo, "branch": branch, "title": title, "body": body, "patch": patch,
             "draft": draft, "base": base})
        return url

    def mark_ready(self, repo, branch):
        if self.pull_request_info(repo, branch)["state"] != "open":
            raise ValueError(f"the pull request for {branch} is no longer open")
        for pr in self.pull_requests:
            if (pr["repo"], pr["branch"]) == (repo, branch):
                pr["draft"] = False
                return pr["url"]

    def relate(self, repo, url, others, heading="Related pull requests"):
        for pr in self.pull_requests:
            if pr["url"] == url:
                pr["body"] = pr["body"].split(f"\n\n## {heading}")[0]
                pr["body"] += f"\n\n## {heading}\n" + "\n".join(f"- {other}" for other in others)

    def push(self, repo, branch, commit, message, patch):
        self._commit(repo, branch, commit, message, patch)
        self.pushes.append({"repo": repo, "branch": branch, "message": message, "patch": patch})
        return f"fake://pull/{repo.rsplit('/', 1)[-1]}/{branch}"

    def merge_default(self, repo, branch):
        where = self._with(repo, branch)
        default = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=repo)
        theirs = _git("rev-parse", "HEAD", cwd=repo)
        if where != repo:
            _git("fetch", "-q", os.path.abspath(repo), "+HEAD:refs/heads/upstream-head", cwd=where)
        with tempfile.TemporaryDirectory() as tmp:
            _git("clone", "-q", "--branch", branch, "--", os.path.abspath(where), tmp)
            if subprocess.run(["git", "merge-base", "--is-ancestor", theirs, "HEAD"], cwd=tmp).returncode == 0:
                return "current", default, None
            merged = subprocess.run(["git", "-c", "user.name=github", "-c", "user.email=github@example.invalid",
                                     "merge", "-q", "--no-ff", "-m", "merge", theirs], cwd=tmp, capture_output=True)
            if merged.returncode:
                return "conflict", default, theirs
            _git("push", "-q", "origin", branch, cwd=tmp)
        return "merged", default, None

    def commit_to(self, repo, branch, commit, message, patch, merged=None):
        with tempfile.TemporaryDirectory() as tmp:
            _git("clone", "-q", "--no-checkout", os.path.abspath(self._with(repo, branch)), tmp)
            _add(tmp, branch, commit, message, patch, merged=merged)
        self.pushes.append({"repo": repo, "branch": branch, "message": message, "patch": patch})
        return next((p["url"] for p in self.pull_requests if (p["repo"], p["branch"]) == (repo, branch)),
                    f"fake://tree/{repo.rsplit('/', 1)[-1]}/{branch}")

    def _commit(self, repo, branch, parent, message, patch, base=None, merged=None):
        if repo not in self._remotes:
            self._remotes[repo] = tempfile.mkdtemp()
            weakref.finalize(self, shutil.rmtree, self._remotes[repo], True)
            _git("clone", "-q", "--bare", "--no-hardlinks", "--", repo, self._remotes[repo])
        # what others have pushed to the repository since; a branch, so that clones below carry the commits
        _git("fetch", "-q", os.path.abspath(repo), "+HEAD:refs/heads/upstream-head", cwd=self._remotes[repo])
        if base and _git("branch", "--list", base, cwd=repo):
            _git("fetch", "-q", os.path.abspath(repo), f"+refs/heads/{base}:refs/heads/{base}", cwd=self._remotes[repo])
        with tempfile.TemporaryDirectory() as tmp:
            _git("clone", "-q", "--no-checkout", self._remotes[repo], tmp)
            if merged:
                _git("fetch", "-q", os.path.abspath(repo), merged, cwd=tmp)
            _add(tmp, branch, parent, message, patch, "--force", merged=merged)


def _add(clone, branch, parent, message, patch, *force, merged=None):
    """Commit the patch on top of parent and push it as the branch."""
    _git("read-tree", parent, cwd=clone)
    if patch:
        _git("apply", "--cached", "--binary", "--whitespace=nowarn", cwd=clone,
             input=patch.encode("utf-8", "surrogateescape"))
    tree = _git("write-tree", cwd=clone)
    new = _git("-c", "user.name=cloud-agent", "-c", "user.email=cloud-agent@example.invalid",
               "commit-tree", tree, "-p", parent, *(["-p", merged] if merged else []), "-m", message, cwd=clone)
    _git("push", "-q", *force, "origin", f"{new}:refs/heads/{branch}", cwd=clone)


def _git(*args, cwd=None, input=None):
    done = subprocess.run(["git", *args], cwd=cwd, input=input, check=True, capture_output=True)
    return done.stdout.decode().strip()


class HashEmbedder:
    """Stands in for the embedding model: words land in buckets, so texts sharing words have similar vectors."""
    name = "hash"

    def embed(self, texts):
        out = []
        for text in texts:
            vector = [0.0] * 128
            for word in re.findall(r"\w+", text.lower()):
                vector[zlib.crc32(word.encode()) % 128] += 1.0
            norm = sum(v * v for v in vector) ** 0.5 or 1.0
            out.append([v / norm for v in vector])
        return out


class MemoryIndex:
    """Stands in for Qdrant: points kept in memory, ranked by meaning and by words, the two fused by rank."""

    def __init__(self):
        self.points, self.searches, self.broken = {}, 0, None

    def upsert(self, points):
        self.points.update({p["id"]: p for p in points})

    def forget(self, item, below=None):
        """Drop the item's points: all of them, or those of versions below `below`."""
        self.points = {i: p for i, p in self.points.items() if p["payload"]["item"] != item
                       or (below is not None and p["payload"]["version"] >= below)}

    def reset(self):
        self.points = {}

    def search(self, dense, sparse, repos, limit):
        self.searches += 1
        if self.broken:
            raise RuntimeError(self.broken)
        mine = [p for p in self.points.values() if p["payload"]["repo"] in repos]
        wanted = dict(zip(sparse["indices"], sparse["values"]))
        by_meaning = sorted(mine, key=lambda p: -sum(a * b for a, b in zip(dense, p["dense"])))
        by_words = sorted(mine, key=lambda p: -sum(v * wanted.get(i, 0) for i, v in zip(
            p["sparse"]["indices"], p["sparse"]["values"])))
        score = {}
        for ranking in (by_meaning, by_words):
            for rank, point in enumerate(ranking):
                score[point["id"]] = score.get(point["id"], 0) + 1 / (60 + rank)
        return [p["payload"] for p in sorted(mine, key=lambda p: -score[p["id"]])[:limit]]
