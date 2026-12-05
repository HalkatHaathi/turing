"""The real Sandbox: a Docker container on the Host, with nothing of the Host mounted into it."""
import hashlib
import os
import subprocess
import sys
import uuid

from .loop import SandboxLost

DOCKERFILE = """\
FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends \\
    ca-certificates curl git python3 python3-pip python3-venv && rm -rf /var/lib/apt/lists/*
RUN ln -s /usr/bin/python3 /usr/local/bin/python
ENV PIP_BREAK_SYSTEM_PACKAGES=1
RUN apt-get update && apt-get install -y --no-install-recommends iptables && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1
"""
# private, link-local, shared (Tailscale) and other non-internet ranges: the Host and its networks
BLOCKED = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
           "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4")
# the usual resolver sits on a blocked address
DNS = ("1.1.1.1", "8.8.8.8")
# shortcut: a network that gives the Host a public IPv4 address would need that address blocked too
_FIREWALL = ("set -e; iptables -A OUTPUT -o lo -j ACCEPT; "
             "iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT; "
             'for range in "$@"; do iptables -A OUTPUT -d "$range" -j REJECT; done')
# the tag follows the recipe, so a changed recipe is never served by a stale image
IMAGE = f"cloud-agent-sandbox:{hashlib.sha256(DOCKERFILE.encode()).hexdigest()[:12]}"
ROOT = "/workspace/repo"
COMMAND_TIMEOUT = 120
# the label naming the Host process a container belongs to
OWNER = "cloud-agent.host-pid"
FILE_TIMEOUT = 60
# protects the Host's memory from endless output
MAX_BYTES = 10_000_000
CPUS = "1"
MEMORY = "2g"
# the backstop for containers that nothing else removes
# shortcut: the container just exits at this age, saving work before then and idle stops are ticket 07
MAX_SECONDS = 90 * 60
# only what package installs need
CAPABILITIES = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")
# output goes to a file, not a pipe, so a background process cannot stall the command
# shortcut: nothing limits the disk a command fills, add a quota if that ever bites
_RUN = ('out=$(mktemp); timeout -s KILL "$2" bash -c "$1" >"$out" 2>&1 </dev/null; code=$?; '
        'head -c "$3" "$out"; rm -f "$out"; exit $code')


class DockerSandbox:
    def __enter__(self):
        if _docker("image", "inspect", IMAGE).returncode:
            _check(_docker("build", "-t", IMAGE, "-", input=DOCKERFILE.encode(), timeout=900))
        _remove_abandoned()
        self.name = f"cloud-agent-{uuid.uuid4().hex[:12]}"
        try:
            _check(_docker(
                "run", "--detach", "--rm", "--init", "--name", self.name, "--workdir", ROOT,
                "--label", f"{OWNER}={os.getpid()}",
                "--cpus", CPUS, "--memory", MEMORY, "--pids-limit", "1024",
                "--cap-drop", "ALL", *[f"--cap-add={c}" for c in CAPABILITIES],
                "--security-opt", "no-new-privileges",
                *[f"--dns={server}" for server in DNS], "--sysctl", "net.ipv6.conf.all.disable_ipv6=1",
                IMAGE, "sleep", str(MAX_SECONDS)))
            # a short-lived helper sets the rules: the Sandbox itself never gets the right to change them
            _check(_docker(
                "run", "--rm", "--network", f"container:{self.name}",
                "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", IMAGE,
                "sh", "-c", _FIREWALL, "sh", *BLOCKED))
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *exc):
        # never raises: a failed cleanup must not replace the Task's real outcome
        try:
            done = _docker("rm", "--force", self.name)
            problem = done.returncode and done.stderr.decode(errors="replace").strip()
        except (OSError, subprocess.TimeoutExpired) as error:
            problem = error
        if problem:
            print(f"could not remove container {self.name}: {problem}", file=sys.stderr)

    def upload(self, source):
        self._checked(_docker("cp", f"{source}/.", f"{self.name}:{ROOT}"))
        self._checked(_docker("exec", self.name, "chown", "-R", "root:root", ROOT))
        # the clone was made on macOS, whose filesystem ignores case; this one does not
        self._checked(_docker("exec", self.name, "git", "-C", ROOT, "config", "core.ignorecase", "false"))

    def read_file(self, path):
        data = self._checked(_docker(
            "exec", self.name, "timeout", "-s", "KILL", str(FILE_TIMEOUT),
            "head", "-c", str(MAX_BYTES + 1), "--", path)).stdout
        if len(data) > MAX_BYTES:
            raise RuntimeError(f"{path} is over {MAX_BYTES} bytes")
        return data.decode()

    def write_file(self, path, content):
        self._checked(_docker(
            "exec", "--interactive", self.name, "timeout", "-s", "KILL", str(FILE_TIMEOUT),
            "bash", "-c", 'mkdir -p "$(dirname -- "$1")" && cat > "$1"', "bash", path,
            input=content.encode("utf-8", "surrogateescape")))

    def run(self, command, timeout=COMMAND_TIMEOUT, workdir=ROOT):
        done = _docker("exec", "--workdir", workdir, self.name, "bash", "-c", _RUN, "bash",
                       command, str(timeout), str(MAX_BYTES + 1), timeout=timeout + 30)
        code, output = done.returncode, done.stdout + done.stderr
        if code:
            self._ensure_alive()
        if code == 137:
            output += f"\nkilled (time limit {timeout} seconds, or out of memory)".encode()
        if len(output) > MAX_BYTES:
            # reported as a failure so that a cut patch is never mistaken for a whole one
            code, output = code or 1, output[:MAX_BYTES] + f"\noutput over {MAX_BYTES} bytes, cut".encode()
        # surrogateescape keeps non-UTF-8 bytes in a patch intact
        return code, output.decode("utf-8", "surrogateescape")

    def _checked(self, done):
        if done.returncode:
            self._ensure_alive()
        return _check(done)

    def _ensure_alive(self):
        state = _docker("inspect", "--format", "{{.State.Running}}", self.name)
        if state.stdout.strip() != b"true":
            raise SandboxLost("the Sandbox is gone: its container is no longer running")


def _remove_abandoned():
    """Remove Sandboxes whose Host process was killed: their interrupted commands would run on."""
    listed = _docker("ps", "--all", "--filter", f"label={OWNER}",
                     "--format", f'{{{{.ID}}}} {{{{.Label "{OWNER}"}}}}')
    for line in listed.stdout.decode().splitlines():
        container, _, pid = line.partition(" ")
        if pid.isdigit() and not _running(int(pid)):
            _docker("rm", "--force", container)


def _running(pid):
    try:
        os.kill(pid, 0)  # signals nothing, only asks whether the process exists
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _docker(*args, input=None, timeout=120):
    return subprocess.run(["docker", *args], input=input, capture_output=True, timeout=timeout)


def _check(done):
    if done.returncode:
        detail = done.stderr.decode(errors="replace").strip()[-2000:]
        raise RuntimeError(detail or f"docker failed with exit code {done.returncode}")
    return done
