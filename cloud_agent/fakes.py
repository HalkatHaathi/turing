"""Stand-ins for the three external systems: Provider, Sandbox and GitHub."""
import os
import signal
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

COMMAND_TIMEOUT = 120


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = iter(replies)

    def complete(self, messages, tools):
        reply = next(self.replies)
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
        self._tmp.cleanup()

    def upload(self, source):
        subprocess.run(["cp", "-R", f"{source}/.", str(self.root)], check=True)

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
    """Clones local git repositories and records pull requests without opening them."""

    def __init__(self):
        self.pull_requests = []

    @contextmanager
    def checkout(self, repo):
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "clone", "-q", "--no-hardlinks", "--", repo, tmp], check=True)
            yield tmp

    def open_pull_request(self, repo, branch, commit, title, body, patch, draft=False):
        url = f"fake://pull/{branch}"
        self.pull_requests.append(
            {"url": url, "repo": repo, "branch": branch, "title": title, "body": body, "patch": patch,
             "draft": draft})
        return url
