"""The real Sandbox: a Docker container on the Host, with nothing of the Host mounted into it."""
import subprocess
import uuid

IMAGE = "cloud-agent-sandbox:1"
DOCKERFILE = """\
FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends \\
    ca-certificates curl git python3 python3-pip python3-venv && rm -rf /var/lib/apt/lists/*
"""
ROOT = "/workspace/repo"
COMMAND_TIMEOUT = 120
CPUS = "1"
MEMORY = "2g"
# shortcut: the container just exits at this age, saving work before then and idle stops are ticket 07
MAX_SECONDS = 90 * 60
# only what package installs need
CAPABILITIES = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")
# output goes to a file, not a pipe, so a background process cannot stall the command
_RUN = 'out=$(mktemp); timeout -s KILL "$2" bash -c "$1" >"$out" 2>&1 </dev/null; code=$?; cat "$out"; exit $code'


class DockerSandbox:
    def __enter__(self):
        if _docker("image", "inspect", IMAGE).returncode:
            _check(_docker("build", "-t", IMAGE, "-", input=DOCKERFILE.encode(), timeout=900))
        self.name = f"cloud-agent-{uuid.uuid4().hex[:12]}"
        _check(_docker(
            "run", "--detach", "--rm", "--init", "--name", self.name, "--workdir", ROOT,
            "--cpus", CPUS, "--memory", MEMORY, "--pids-limit", "1024",
            "--cap-drop", "ALL", *[f"--cap-add={c}" for c in CAPABILITIES],
            "--security-opt", "no-new-privileges", IMAGE, "sleep", str(MAX_SECONDS)))
        return self

    def __exit__(self, *exc):
        _docker("rm", "--force", self.name)

    def upload(self, source):
        _check(_docker("cp", f"{source}/.", f"{self.name}:{ROOT}"))
        _check(_docker("exec", self.name, "chown", "-R", "root:root", ROOT))

    def read_file(self, path):
        return _check(_docker("exec", self.name, "cat", "--", path)).stdout.decode()

    def write_file(self, path, content):
        _check(_docker("exec", "--interactive", self.name, "bash", "-c",
                       'mkdir -p "$(dirname -- "$1")" && cat > "$1"', "bash", path,
                       input=content.encode()))

    def run(self, command, timeout=COMMAND_TIMEOUT):
        done = _docker("exec", self.name, "bash", "-c", _RUN, "bash", command, str(timeout),
                       timeout=timeout + 30)
        output = done.stdout + done.stderr
        if done.returncode == 137:
            output += f"\nkilled (time limit {timeout} seconds, or out of memory)".encode()
        # surrogateescape keeps non-UTF-8 bytes in a patch intact
        return done.returncode, output.decode("utf-8", "surrogateescape")


def _docker(*args, input=None, timeout=120):
    return subprocess.run(["docker", *args], input=input, capture_output=True, timeout=timeout)


def _check(done):
    if done.returncode:
        raise RuntimeError(done.stderr.decode(errors="replace").strip()[-2000:])
    return done
