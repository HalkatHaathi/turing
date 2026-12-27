"""The real Sandbox: a Docker container on the Host, with nothing of the Host mounted into it."""
import functools
import hashlib
import http.client
import ipaddress
import json
import os
import re
import secrets
import shlex
import string
import threading
import time
import subprocess
import sys
import urllib.request
import uuid

from . import insights
from .live import TERMINAL
from .loop import SandboxLost

DOCKERFILE = """\
FROM node:22-slim
RUN apt-get update && apt-get install -y --no-install-recommends \\
    ca-certificates curl git python3 python3-pip python3-venv && rm -rf /var/lib/apt/lists/*
RUN ln -s /usr/bin/python3 /usr/local/bin/python
ENV PIP_BREAK_SYSTEM_PACKAGES=1
RUN apt-get update && apt-get install -y --no-install-recommends iptables && rm -rf /var/lib/apt/lists/*
ENV PYTHONDONTWRITEBYTECODE=1
# the editor (VS Code in a browser): Coder's release, pinned and checked against the digest GitHub lists for it
ENV CODE_SERVER=4.149.0
RUN arch=$(dpkg --print-architecture) \\
    && case "$arch" in amd64) sum=2a6afc1696d11214b03ac6114e7a46e87d6454efb022f9d5bee4d1fd10e510c1;; \\
       arm64) sum=f9b22c68c3a6a4ecacd06ff6ad800f2913af33c6c87dfa5715f0b54fedbc7067;; esac \\
    && curl -fsSL -o /tmp/cs.tgz https://github.com/coder/code-server/releases/download/v$CODE_SERVER/code-server-$CODE_SERVER-linux-$arch.tar.gz \\
    && echo "$sum  /tmp/cs.tgz" | sha256sum -c - \\
    && mkdir -p /usr/local/lib/code-server && tar -xzf /tmp/cs.tgz -C /usr/local/lib/code-server --strip-components=1 \\
    && ln -s /usr/local/lib/code-server/bin/code-server /usr/local/bin/code-server && rm /tmp/cs.tgz
# the agent's browser, which people can watch: a screen, a VNC server for it and a web view of that
RUN apt-get update && apt-get install -y --no-install-recommends chromium xvfb x11vnc novnc websockify \\
    && rm -rf /var/lib/apt/lists/*
"""
EDITOR_PORT = 8080
VIEWER_PORT = 6080
# starts the screen, the browser (driven over its debugging port, on this Sandbox only), and the view of it
_BROWSER_START = (
    "Xvfb :99 -screen 0 1280x800x24 & sleep 1; "
    "DISPLAY=:99 chromium --no-sandbox --disable-gpu --no-first-run --remote-debugging-port=9222 "
    "--window-size=1280,800 --user-data-dir=/tmp/chrome about:blank & "
    'x11vnc -display :99 -rfbport 5900 -localhost -forever -shared -quiet -passwd "$VNC_PW" & '
    f"websockify --web /usr/share/novnc {VIEWER_PORT} localhost:5900 & wait")
# drives the browser over the Chrome DevTools protocol, with what Node itself provides
_BROWSER_JS = r"""
const [action, raw] = process.argv.slice(2);
const args = JSON.parse(raw || "{}");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const page = (await (await fetch("http://127.0.0.1:9222/json")).json()).find((t) => t.type === "page");
  const ws = new WebSocket(page.webSocketDebuggerUrl);
  await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = no; });
  let n = 0; const waiting = new Map(); const seen = [];
  ws.onmessage = (m) => { const d = JSON.parse(m.data); if (d.id && waiting.has(d.id)) { waiting.get(d.id)(d); waiting.delete(d.id); } else seen.push(d.method); };
  const send = (method, params = {}) => new Promise((r) => { const id = ++n; waiting.set(id, r); ws.send(JSON.stringify({ id, method, params })); });
  const value = async (expression) => (await send("Runtime.evaluate", { expression, returnByValue: true })).result.result.value;
  let text = "", image = null;
  if (action === "open") {
    await send("Page.enable"); await send("Page.navigate", { url: args.url });
    for (let i = 0; i < 200 && !seen.includes("Page.loadEventFired"); i++) await sleep(100);
    text = `opened ${args.url}: ${await value("document.title")}`;
  } else if (action === "click") {
    for (const type of ["mousePressed", "mouseReleased"]) await send("Input.dispatchMouseEvent", { type, x: +args.x, y: +args.y, button: "left", clickCount: 1 });
    text = `clicked ${args.x}, ${args.y}`;
  } else if (action === "type") {
    await send("Input.insertText", { text: String(args.text).replace(/\n$/, "") });
    if (String(args.text).endsWith("\n")) for (const type of ["keyDown", "keyUp"]) await send("Input.dispatchKeyEvent", { type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13, text: "\r" });
    text = "typed";
  } else if (action === "screenshot") {
    image = (await send("Page.captureScreenshot", { format: "jpeg", quality: 60 })).result.data;
    text = "screenshot of the page; click positions are pixels in this picture";
  } else if (action === "text") {
    text = String(await value("document.title + '\\n' + document.body.innerText")).slice(0, 8000);
  } else if (action === "url") {
    text = String(await value("location.href"));
  } else if (action === "reload") {
    await send("Page.reload"); text = "reloaded";
  } else text = "error: unknown browser action " + action;
  console.log(JSON.stringify({ text, image })); process.exit(0);
})().catch((e) => { console.log(JSON.stringify({ text: "error: " + e.message })); process.exit(1); });
"""
EDITOR_WAIT = 90
# private, link-local, shared (Tailscale) and other non-internet ranges: the Host and its networks
BLOCKED = ("0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
           "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4")
# the usual resolver sits on a blocked address
DNS = ("1.1.1.1", "8.8.8.8")
_FIREWALL = ("set -e; iptables -A OUTPUT -o lo -j ACCEPT; "
             "iptables -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT; "
             'for range in "$@"; do iptables -A OUTPUT -d "$range" -j REJECT; done')


@functools.lru_cache(maxsize=1)
def host_addresses():
    """The Host's own public IPv4 addresses, which a Sandbox must not reach either: HOST_PUBLIC_IP (comma separated),
    or on EC2 what the instance metadata says. None on a laptop, where there is none to read."""
    named = [a.strip() for a in os.environ.get("HOST_PUBLIC_IP", "").split(",") if a.strip()]
    if named:
        return [f"{ipaddress.IPv4Address(a)}/32" for a in named]  # a mistyped address stops the start
    try:  # IMDSv2; the metadata address itself is blocked for Sandboxes by 169.254.0.0/16
        base = "http://169.254.169.254/latest"
        token = urllib.request.urlopen(urllib.request.Request(
            f"{base}/api/token", method="PUT", headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"}), timeout=1).read()
        found = urllib.request.urlopen(urllib.request.Request(
            f"{base}/meta-data/public-ipv4", headers={"X-aws-ec2-metadata-token": token.decode()}), timeout=1).read()
        return [f"{ipaddress.IPv4Address(found.decode().strip())}/32"]
    except (OSError, ValueError):
        return []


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
# the container exits at this age whatever it is doing, the backstop for any that nothing else removes;
# the Task service stops starting work before then
MAX_SECONDS = 90 * 60
# only what package installs need
CAPABILITIES = ("CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID")
# output goes to a file, not a pipe, so a background process cannot stall the command
# shortcut: nothing limits the disk a command fills, add a quota if that ever bites
_RUN = ('out=$(mktemp); timeout -s KILL "$2" bash -c "$1" >"$out" 2>&1 </dev/null; code=$?; '
        'head -c "$3" "$out"; rm -f "$out"; exit $code')


_building, _failed = threading.Lock(), [0, None]  # how many builds failed, and why the last one did


def _ensure_image():
    """Build the image if it is missing: one Task builds, and those that start meanwhile share how it went."""
    before = _failed[0]
    if not _docker("image", "inspect", IMAGE).returncode:
        return
    with _building:
        if _failed[0] != before:  # the build waited for failed; trying it once per waiting Task would take hours
            raise _failed[1]
        if not _docker("image", "inspect", IMAGE).returncode:
            return
        try:
            _check(_docker("build", "-t", IMAGE, "-", input=DOCKERFILE.encode(), timeout=900))
        except Exception as error:
            _failed[:] = _failed[0] + 1, error
            raise


class DockerSandbox:
    def __enter__(self):
        with insights.timed("sandbox", "start"):
            return self._start()

    def _start(self):
        _ensure_image()
        _remove_abandoned()
        self.name = f"cloud-agent-{uuid.uuid4().hex[:12]}"
        try:
            _check(_docker(
                "run", "--detach", "--rm", "--init", "--name", self.name, "--workdir", ROOT,
                "--label", f"{OWNER}={os.getpid()}",
                "--publish", f"127.0.0.1::{EDITOR_PORT}", "--publish", f"127.0.0.1::{VIEWER_PORT}",  # Host only
                "--cpus", CPUS, "--memory", MEMORY, "--pids-limit", "1024",
                "--cap-drop", "ALL", *[f"--cap-add={c}" for c in CAPABILITIES],
                "--security-opt", "no-new-privileges",
                *[f"--dns={server}" for server in DNS], "--sysctl", "net.ipv6.conf.all.disable_ipv6=1",
                IMAGE, "sleep", str(MAX_SECONDS)))
            # a short-lived helper sets the rules: the Sandbox itself never gets the right to change them
            _check(_docker(
                "run", "--rm", "--network", f"container:{self.name}",
                "--cap-drop", "ALL", "--cap-add", "NET_ADMIN", IMAGE,
                "sh", "-c", _FIREWALL, "sh", *BLOCKED, *host_addresses()))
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

    def editor(self):
        """Start the editor; return (its port on the Host, the headers that get a request admitted).

        It asks for a password that only the Host knows and signs in once itself, so that the creator
        never sees a login and nothing else on this machine can use the port.
        """
        if not hasattr(self, "_secret"):  # a second try only signs in again: one editor per Sandbox
            self._secret = secrets.token_urlsafe(24)
            # dark, and without the chat panel; the Sandbox is new, so there is nothing of the person's to overwrite
            self.write_file("/root/.local/share/code-server/User/settings.json", json.dumps({
                "workbench.colorTheme": "Default Dark Modern", "chat.disableAIFeatures": True,
                "workbench.secondarySideBar.defaultVisibility": "hidden", "workbench.startupEditor": "none"}))
            # the value goes by the environment, not the command line, where `ps` would show it
            self._checked(_docker(
                "exec", "--detach", "--env", "PASSWORD", self.name, "code-server",
                "--bind-addr", f"0.0.0.0:{EDITOR_PORT}", "--auth", "password", "--disable-telemetry",
                "--disable-update-check", "--disable-proxy", ROOT, env={**os.environ, "PASSWORD": self._secret}))
        secret = self._secret
        shown = self._checked(_docker("port", self.name, f"{EDITOR_PORT}/tcp")).stdout.decode()
        found = re.search(r"127\.0\.0\.1:(\d+)", shown)
        if not found:
            raise RuntimeError("the editor's port is not published on this machine only")
        port = int(found.group(1))
        deadline = time.monotonic() + EDITOR_WAIT
        while True:
            try:
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                connection.request("POST", "/login", f"password={secret}",
                                   {"Content-Type": "application/x-www-form-urlencoded"})
                cookies = [v for k, v in connection.getresponse().getheaders() if k.lower() == "set-cookie"]
                connection.close()
                if cookies:
                    return port, {"Cookie": cookies[0].split(";")[0]}
            except (OSError, http.client.HTTPException):
                pass
            if time.monotonic() > deadline:
                raise RuntimeError("the editor did not start")
            time.sleep(1)

    def terminal(self):
        """A shell in this Sandbox, as a process speaking the protocol of live.TERMINAL."""
        return subprocess.Popen(
            ["docker", "exec", "--interactive", "--workdir", ROOT, self.name, "python3", "-I", "-u", "-c", TERMINAL],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def browser(self, action, args):
        """Do one thing in the agent's browser: (what happened, a picture as base64 or None)."""
        with insights.timed("browser", action):
            self._start_browser()
            _, output = self.run(f"node /opt/browser.js {shlex.quote(action)} {shlex.quote(json.dumps(args))}",
                                 workdir="/tmp", timeout=60)
        try:
            answer = json.loads(output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            raise RuntimeError(f"the browser answered with something else: {output[-300:]}") from None
        return answer["text"], answer.get("image")

    def viewer(self):
        """(port on the Host, headers, query) of the web view of the browser; its VNC password is the secret."""
        self._start_browser()
        shown = self._checked(_docker("port", self.name, f"{VIEWER_PORT}/tcp")).stdout.decode()
        found = re.search(r"127\.0\.0\.1:(\d+)", shown)
        if not found:
            raise RuntimeError("the viewer's port is not published on this machine only")
        return int(found.group(1)), {}, f"password={self._vnc}"

    def _start_browser(self):
        with self.__dict__.setdefault("_start_lock", threading.Lock()):  # the agent and the viewer may both ask
            if hasattr(self, "_vnc"):
                return
            # the most a VNC password holds is eight characters
            password = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
            self.write_file("/opt/browser.js", _BROWSER_JS)
            self._checked(_docker("exec", "--detach", "--env", "VNC_PW", self.name, "sh", "-c", _BROWSER_START,
                                  env={**os.environ, "VNC_PW": password}))
            deadline = time.monotonic() + 60
            while self.run("curl -sf http://127.0.0.1:9222/json/version", workdir="/tmp", timeout=10)[0]:
                if time.monotonic() > deadline:  # not marked as started, so the next call starts it again
                    raise RuntimeError("the browser did not start")
                time.sleep(1)
            self._vnc = password

    def upload(self, source, into=""):
        target = f"{ROOT}/{into}" if into else ROOT
        if into:
            self._checked(_docker("exec", self.name, "mkdir", "-p", target))
        self._checked(_docker("cp", f"{source}/.", f"{self.name}:{target}"))
        self._checked(_docker("exec", self.name, "chown", "-R", "root:root", target))
        # the clone was made on macOS, whose filesystem ignores case; this one does not
        self._checked(_docker("exec", self.name, "git", "-C", target, "config", "core.ignorecase", "false"))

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


def _docker(*args, input=None, timeout=120, env=None):
    return subprocess.run(["docker", *args], input=input, capture_output=True, timeout=timeout, env=env)


def _check(done):
    if done.returncode:
        detail = done.stderr.decode(errors="replace").strip()[-2000:]
        raise RuntimeError(detail or f"docker failed with exit code {done.returncode}")
    return done
