"""The web app: one page and a small JSON API. Identity is whoever Tailscale says is on the other end.

Serve only on this machine and let `tailscale serve` put it on the tailnet: it adds the
Tailscale-User-Login header, and no other way in may reach this port.
"""
import base64
import hashlib
import json
import http.client
import mimetypes
import select
import socket
import struct
import threading
import posixpath
import re
import subprocess
import time
import urllib.parse
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import repos
from .automations import EVERY
from .connectors import ConnectorError
from .context import BINARY, LOCK_FILES, SKIP_DIRS, TEXT_NAMES, TEXT_TYPES, task_scope

IDENTITY = "Tailscale-User-Login"
_STATIC = Path(__file__).parent / "static"
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_BIG = ("patch", "image")
MAX_UPLOAD = 50_000_000
# Next.js puts small inline scripts and styles in the page; everything the page shows comes from the API as text
_CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'"


def is_github_repo(repo):
    # anything else could be a path on this machine, which the Sandbox would be given
    return bool(_REPO.fullmatch(repo)) and not repo.startswith(".") and ".." not in repo


def _attached(repo, attach, repo_ok):
    """Full names of the attached repositories (given as names, or owner/name of the same owner), or None if wrong."""
    if attach in (None, []):
        return []
    owner = repo.split("/")[0]
    if not isinstance(attach, list) or not all(isinstance(a, str) for a in attach):
        return None
    full = [a.strip() if "/" in a else f"{owner}/{a.strip()}" for a in attach]
    ok = all(is_github_repo(f) and f.split("/")[0] == owner and repo_ok(f) for f in full)
    return full if ok else None


def _public(event):
    # whole patches are far too big to stream, and screenshots show what only the creator may see
    return {(k + "_size" if k in _BIG else k): (len(v) if k in _BIG else v) for k, v in event.items()}


def _data(body):
    """The bytes of an uploaded PDF or DOCX, sent as base64 in `data`; None if there is none."""
    data = body.get("data")
    if data is None:
        return None
    try:
        return base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        raise ValueError("send the file as base64") from None


def _words(value):
    if not isinstance(value, str):
        raise ValueError("send the words as text")
    return value


_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE = 1_000_000


def _frame(data, opcode=2):
    size = len(data)
    head = bytes([size]) if size < 126 else b"\x7e" + struct.pack(">H", size) if size < 65536 \
        else b"\x7f" + struct.pack(">Q", size)
    return bytes([0x80 | opcode]) + head + data


def _message(stream):
    """(opcode, payload) of one WebSocket frame from a browser, or (8, b"") at the end."""
    head = stream.read(2)
    if len(head) < 2 or not head[0] & 0x80 or not head[1] & 0x80:  # whole, masked frames only
        return 8, b""
    size = head[1] & 0x7f
    if size > 125:
        size = int.from_bytes(stream.read(2 if size == 126 else 8), "big")
    if size > MAX_MESSAGE:
        return 8, b""
    mask, data = stream.read(4), stream.read(size)
    return head[0] & 0x0f, bytes(b ^ mask[i % 4] for i, b in enumerate(data))


class _Server(ThreadingHTTPServer):
    request_queue_size = 128  # a page asks for many files at once; the default of 5 resets some of them


def make_server(service, host="127.0.0.1", port=8080, repo_ok=is_github_repo, dev_user=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", _CSP)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def asset(self, parts):
            # built by `npm run build` in web/; only files inside the static folder are ever served
            path = _STATIC.joinpath(*parts).resolve()
            if not path.is_relative_to(_STATIC.resolve()) or not path.is_file():
                return self.send(404, {"error": "not found"})
            kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send(200, path.read_bytes(), kind + ("; charset=utf-8" if kind.startswith("text/") or "javascript" in kind else ""))

        def editor(self, person, parts, url):
            """Pass the creator's browser through to the editor in the Task's Sandbox, with the secret it needs."""
            task_id = parts[1]
            prefix = f"/{parts[0]}/{task_id}"
            # a page of another site could otherwise open the terminal as this person
            origin = self.headers.get("Origin")
            if (origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host")) \
                    or self.headers.get("Sec-Fetch-Site") == "cross-site":
                return self.send(403, {"error": "another site may not act for you"})
            if url.path == prefix:
                self.send_response(308)
                self.send_header("Location", prefix + "/" + (f"?{url.query}" if url.query else ""))
                self.send_header("Content-Length", "0")
                return self.end_headers()
            rest = url.path[len(prefix):]
            if rest.startswith("//"):
                return self.send(400, {"error": "bad path"})
            # Sandbox servers would run as part of this site: refused however the path is written
            shown = posixpath.normpath(re.sub("/+", "/", urllib.parse.unquote(rest)) or "/").lower()
            if shown.startswith(("/proxy", "/absproxy")):
                return self.send(404, {"error": "not found"})
            kind = "viewer" if parts[0] == "browser" else "editor"
            try:
                port, extra, *query = service.viewer(task_id, person) if kind == "viewer" else service.editor(task_id, person)
            except KeyError:
                return self.send(404, {"error": "this Task has no Sandbox in use"})
            except PermissionError as error:
                return self.send(403, {"error": str(error)})
            except ValueError as error:
                return self.send(409, {"error": str(error)})
            except RuntimeError:
                return self.send(502, {"error": "the editor did not start"})
            if kind == "viewer" and rest == "/":  # in with the password that only the Host knows
                where = f"{prefix}/vnc.html?autoconnect=1&resize=scale&path={parts[0]}/{task_id}/websockify&{query[0]}"
                task = service.task(task_id)
                if task["status"] in ("queued", "running") and task["browser"] != "person":
                    where += "&view_only=1"  # watching only, until the creator has taken over
                self.send_response(302)
                self.send_header("Location", where)
                self.send_header("Content-Length", "0")
                return self.end_headers()
            target = rest + (f"?{url.query}" if url.query else "")
            where = f"127.0.0.1:{port}"
            if "Transfer-Encoding" in self.headers:
                return self.send(400, {"error": "send a body with a length"})
            length = self.headers.get("Content-Length") or "0"
            if not length.isdigit() or int(length) > MAX_UPLOAD:
                return self.send(413 if length.isdigit() else 400, {"error": "that body is not accepted"})
            skip = {"host", "cookie", "authorization", "origin", "content-length", "tailscale-user-login"}
            headers = {k: v for k, v in self.headers.items() if k.lower() not in skip}
            headers.update(extra)
            headers["Host"] = where
            if self.headers.get("Origin"):  # the editor refuses an origin that is not its own
                headers["Origin"] = f"http://{where}"
            if self.headers.get("Upgrade", "").lower() == "websocket":
                return self.tunnel(task_id, port, f"{self.command} {target} HTTP/1.1", headers)
            body = self.rfile.read(int(length)) if int(length) else None
            # shortcut: whole responses are read before they are sent on, so there is no streaming
            upstream = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
            try:
                upstream.request(self.command, target, body, headers)
                answer = upstream.getresponse()
                data = answer.read()
            except (OSError, http.client.HTTPException):
                return self.send(502, {"error": "the editor did not answer"})
            finally:
                upstream.close()
            self.send_response(answer.status)
            for key, value in answer.getheaders():
                if key.lower() not in ("transfer-encoding", "connection", "content-length", "keep-alive"):
                    self.send_header(key, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def terminal(self, person, task_id):
            """A shell in the Task's Sandbox over a WebSocket, for its creator, from this site's own page only."""
            origin, key = self.headers.get("Origin"), self.headers.get("Sec-WebSocket-Key")
            if not origin or urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                return self.send(403, {"error": "another site may not act for you"})
            if self.headers.get("Upgrade", "").lower() != "websocket" or not key:
                return self.send(400, {"error": "the terminal speaks only over a WebSocket"})
            try:
                shell = service.open_terminal(task_id, person)
            except PermissionError as error:
                return self.send(403, {"error": str(error)})
            except (KeyError, LookupError) as error:
                return self.send(404, {"error": "this Task has no Sandbox in use"})
            except ValueError as error:
                return self.send(409, {"error": str(error)})
            self.close_connection = True
            accept = base64.b64encode(hashlib.sha1((key + _WS_MAGIC).encode()).digest()).decode()
            self.wfile.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                             f"Sec-WebSocket-Accept: {accept}\r\n\r\n".encode())
            self.wfile.flush()
            sending = threading.Lock()

            def send(data, opcode=2):
                with sending:
                    self.connection.sendall(_frame(data, opcode))

            def output():
                touched = time.monotonic()
                try:
                    while True:
                        ready = select.select([shell.stdout], [], [], 30)[0]
                        if time.monotonic() - touched > 60:  # an open terminal is not idle
                            service.touch(task_id)
                            touched = time.monotonic()
                        if not ready:
                            continue
                        data = shell.stdout.read1(65536)
                        if not data:
                            break
                        send(data)
                    send(b"", 8)
                    self.connection.shutdown(socket.SHUT_RDWR)  # the reader below then ends too
                except (OSError, ValueError):
                    with suppress(OSError, ValueError):  # nobody listens: drain, so the shell can still be hung up
                        while shell.stdout.read1(65536):
                            pass

            reader = threading.Thread(target=output, daemon=True)
            reader.start()
            try:
                while True:
                    opcode, data = _message(self.rfile)
                    if opcode == 8:
                        break
                    if opcode == 9:
                        send(data, 10)
                    elif opcode in (1, 2):
                        asked = json.loads(data)
                        size = asked.get("resize")
                        clean = {"resize": [max(1, min(int(n), 1000)) for n in size[:2]]} if size \
                            else {"in": str(asked.get("in", ""))}
                        shell.stdin.write((json.dumps(clean) + "\n").encode())  # one line, whatever was sent
                        shell.stdin.flush()
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            finally:
                with suppress(OSError):
                    shell.stdin.close()  # the shell is hung up
                try:
                    shell.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    shell.kill()
                reader.join(timeout=5)
                shell.stdout.close()

        def tunnel(self, task_id, port, line, headers):
            try:
                upstream = socket.create_connection(("127.0.0.1", port), timeout=10)
            except OSError:
                return self.send(502, {"error": "the editor did not answer"})
            upstream.settimeout(None)
            upstream.sendall((line + "\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n").encode())
            self.close_connection = True
            pair, last = (self.connection, upstream), time.monotonic()
            try:
                while True:
                    ready, _, _ = select.select(pair, [], [], 30)
                    for source in ready:
                        data = source.recv(65536)
                        if not data:
                            return
                        (upstream if source is self.connection else self.connection).sendall(data)
                    if time.monotonic() - last > 60:  # a long session is not idle
                        service.touch(task_id)
                        last = time.monotonic()
            except OSError:
                pass
            finally:
                upstream.close()

        def who(self):
            # dev_user: for trying the app on this machine without Tailscale; everyone is then that person
            person = (self.headers.get(IDENTITY) or dev_user or "").strip()
            if not person:
                self.send(401, {"error": "open this through Tailscale: no identity was given"})
            return person

        def live(self, status, act):
            """Answer with what happens in a Task's Sandbox."""
            try:
                return self.send(status, act())
            except PermissionError as error:
                return self.send(403, {"error": str(error)})
            except KeyError:
                return self.send(404, {"error": "no such Task"})
            except LookupError as error:
                return self.send(404, {"error": str(error)})
            except ValueError as error:
                return self.send(409, {"error": str(error)})
            except Exception:  # details stay out of the reply
                return self.send(500, {"error": "that could not be done"})

        def connector_route(self, service, parts, body, person, repo_ok):
            """Add, check or remove a Connector, or let the Host owner allow private addresses."""
            registry = service.connectors
            try:
                if parts == ["api", "connectors", "private"]:
                    registry.set_allow_private(body.get("allow") is True, person)
                    return self.send(200, {"allow_private": registry.allow_private()})
                if parts == ["api", "connectors"]:
                    repo = _words(body.get("repo"))
                    if not repo_ok(repo) or repo.startswith("task:"):
                        return self.send(400, {"error": "give a GitHub repository as owner/name"})
                    if body.get("acknowledged") is not True:
                        return self.send(400, {"error": "confirm that your team's Tasks will act with your login"})
                    service.add_connector(repo, _words(body.get("name")), _words(body.get("url")), _words(body.get("token")), person)
                    return self.send(201, {"connectors": registry.list(repo, person)})
                if parts[3] == "remove":
                    service.remove_connector(int(parts[2]), person)
                    return self.send(200, {})
                if parts[3] == "check":
                    registry.check(int(parts[2]))
                    return self.send(200, {})
                return self.send(404, {"error": "no such route"})
            except PermissionError as error:
                return self.send(403, {"error": str(error)})
            except KeyError:
                return self.send(404, {"error": "no such Connector"})
            except ConnectorError as error:
                return self.send(400, {"error": str(error)})

        def do_GET(self):
            person = self.who()
            if not person:
                return
            url = urllib.parse.urlsplit(self.path)
            parts = url.path.strip("/").split("/")
            if self.path.startswith(("/editor/", "/browser/")) and len(parts) >= 2:
                return self.editor(person, parts, url)
            if len(parts) == 3 and parts[0] == "terminal" and parts[2] == "ws":
                return self.terminal(person, parts[1])
            if url.path == "/" or parts[0] == "tasks":  # the page routes by itself, from the hash
                return self.send(200, (_STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if parts[0] != "api":
                return self.asset(parts)
            if parts == ["api", "risky"]:
                return self.send(200, service.risky.get(person) if service.risky else [])
            if parts == ["api", "providers"]:
                return self.send(200, service.providers.names(person) if service.providers else [])
            if parts == ["api", "automations"]:
                return self.send(200, service.automations.list(person))
            if parts == ["api", "context", "usage"] and service.context:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                if not repo_ok(repo) or repo.startswith("task:"):
                    return self.send(200, {})
                return self.send(200, {"caps": service.context.caps(), "usage": service.context.usage(repo),
                                       "rules": {"skip_dirs": sorted(SKIP_DIRS), "types": sorted(TEXT_TYPES),
                                                 "names": sorted(TEXT_NAMES | LOCK_FILES), "binary": sorted(BINARY)},
                                       "owner": person is not None and person == service.context.owner})
            if parts == ["api", "connectors"] and service.connectors:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                return self.send(200, {
                    "connectors": service.connectors.list(repo, person) if repo_ok(repo) and not repo.startswith("task:") else [],
                    "allow_private": service.connectors.allow_private(),
                    "owner": person is not None and person == service.connectors.owner})
            if parts == ["api", "findings"] and service.context:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                return self.send(200, service.findings(repo, person) if repo_ok(repo) and not repo.startswith("task:") else [])
            if parts == ["api", "context"] and service.context:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                return self.send(200, service.context.items(repo, person) if repo_ok(repo) and not repo.startswith("task:") else [])
            if parts[:2] == ["api", "tasks"] and len(parts) == 2:
                return self.send(200, service.tasks())
            if parts[:2] == ["api", "tasks"] and len(parts) in (3, 4):
                try:
                    task = service.task(parts[2])
                except KeyError:
                    return self.send(404, {"error": "no such Task"})
                if len(parts) == 3:
                    return self.send(200, {**task, "mine": task["creator"] == person, "editor": task["creator"] == person and service.has_editor(parts[2]),
                                           "watch": task["creator"] == person and service.has_viewer(parts[2])})
                if parts[3] == "usage":
                    return self.send(200, service.context_use(parts[2]))
                if parts[3] == "context" and service.context:
                    return self.send(200, service.context.items(task_scope(parts[2]), person)
                                     if task["creator"] == person else [])
                if parts[3] in ("files", "file", "edits", "address"):
                    where = urllib.parse.parse_qs(url.query).get("path", [""])[0]
                    return self.live(200, lambda: service.list_files(parts[2], person, where) if parts[3] == "files"
                                     else service.read_file(parts[2], person, where) if parts[3] == "file"
                                     else service.hand_edits(parts[2], person) if parts[3] == "edits"
                                     else {"url": service.browser_address(parts[2], person)})
                if parts[3] == "changes":
                    return self.send(200, {"patch": service.changes(parts[2]),
                                           "repos": service.changes_by_repo(parts[2])})
                if parts[3] == "events":
                    seen = urllib.parse.parse_qs(url.query).get("after", ["0"])[0]
                    after = int(seen) if seen.isdigit() else 0
                    return self.send(200, [_public(e) for e in service.events(parts[2])[after:]])
            self.send(404, {"error": "not found"})

        def do_PUT(self):
            self.do_POST()

        do_DELETE = do_PATCH = do_PUT

        def do_POST(self):
            person = self.who()
            if not person:
                return
            parts = self.path.split("?")[0].strip("/").split("/")
            if self.path.startswith(("/editor/", "/browser/")) and len(parts) >= 2:
                return self.editor(person, parts, urllib.parse.urlsplit(self.path))
            if self.command != "POST":
                return self.send(405, {"error": "not allowed"})
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                return self.send(403, {"error": "another site may not act for you"})
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.send(415, {"error": "send JSON"})
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0),
                                                 # a file the editor may save, at four bytes a character
                                                 # a folder may be 50 MB, which is sent as JSON text
                                                 60_000_000 if parts[:3] == ["api", "context", "folder"] else
                                                 12_000_000 if parts[:2] == ["api", "context"] or parts == ["api", "tasks"]
                                                 or parts[-1:] == ["context"]  # a 10 MB file, as JSON
                                                 else 2_500_000 if parts[-1:] == ["file"] else 1_000_000)))
            except ValueError:
                body = None
            if not isinstance(body, dict):
                return self.send(400, {"error": "send a JSON object"})
            parts = self.path.strip("/").split("/")
            try:
                if parts == ["api", "risky"] and service.risky:
                    patterns = body.get("patterns")
                    if not isinstance(patterns, list):
                        return self.send(400, {"error": "send a list of patterns"})
                    try:
                        service.risky.set(person, patterns)
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(200, service.risky.get(person))
                if parts == ["api", "providers"] and service.providers:
                    try:
                        service.providers.add(
                            person, *(_words(body.get(k)) for k in ("name", "format", "model", "key")),
                            base_url=_words(body.get("base_url", "")),
                            window=body.get("window"), compact_at=body.get("compact_at"))
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(201, service.providers.names(person))
                if parts[:2] == ["api", "providers"] and len(parts) == 4 and parts[3] == "remove" \
                        and service.providers:
                    service.providers.remove(person, urllib.parse.unquote(parts[2]))
                    return self.send(200, service.providers.names(person))
                if parts[:2] == ["api", "connectors"] and service.connectors and (len(parts) == 2 or parts[2] == "private"
                                                                              or (len(parts) == 4 and parts[2].isdigit())):
                    return self.connector_route(service, parts, body, person, repo_ok)
                if parts[:2] == ["api", "findings"] and len(parts) == 4 and parts[2].isdigit() and service.context \
                        and parts[3] in ("approve", "reject", "delete"):
                    claim, replaces = body.get("claim"), body.get("replaces")
                    if not ((claim is None or isinstance(claim, str)) and (replaces is None or isinstance(replaces, int))):
                        return self.send(400, {"error": "claim is text and replaces a number"})
                    try:
                        service.decide_finding(int(parts[2]), person, parts[3], claim, replaces)
                    except PermissionError as error:
                        return self.send(403, {"error": str(error)})
                    except KeyError:
                        return self.send(404, {"error": "no such finding"})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(200, {})
                if parts == ["api", "context", "caps"] and service.context:
                    try:
                        return self.send(200, service.context.set_caps(body.get("caps"), person))
                    except PermissionError as error:
                        return self.send(403, {"error": str(error)})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                if parts[:3] == ["api", "context", "folder"] and len(parts) in (3, 4) and service.context:
                    repo, folder = _words(body.get("repo")), _words(body.get("folder"))
                    if not repo_ok(repo) or repo.startswith("task:"):
                        return self.send(400, {"error": "give a GitHub repository as owner/name"})
                    try:
                        if len(parts) == 4:
                            if parts[3] != "remove":
                                return self.send(404, {"error": "no such route"})
                            if not service.delete_folder(repo, folder, person):
                                return self.send(404, {"error": "no such folder"})
                            return self.send(200, {})
                        done = service.replace_folder(repo, folder, body.get("files"), person)
                    except PermissionError as error:
                        return self.send(403, {"error": str(error)})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(200, {"added": done["added"], "replaced": done["replaced"],
                                           "unchanged": done["unchanged"], "removed": done["removed"],
                                           "skipped": [{"path": p, "reason": r} for p, r in done["skipped"]]})
                if parts == ["api", "context"] and service.context:
                    repo = _words(body.get("repo"))
                    if not repo_ok(repo) or repo.startswith("task:"):
                        return self.send(400, {"error": "give a GitHub repository as owner/name"})
                    try:
                        service.context.add(repo, _words(body.get("title", "")), body.get("text"), person,
                                            name=body.get("name") if isinstance(body.get("name"), str) else None,
                                            data=_data(body))
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(201, service.context.items(repo, person))
                if parts[:2] == ["api", "context"] and len(parts) == 4 and parts[2].isdigit() and service.context \
                        and parts[3] in ("replace", "remove"):
                    item = int(parts[2])
                    try:
                        if parts[3] == "replace":
                            service.replace_context(item, _words(body.get("title", "")), body.get("text"), person,
                                                    name=body.get("name") if isinstance(body.get("name"), str) else None,
                                                    data=_data(body))
                        else:
                            service.delete_context(item, person)
                    except PermissionError as error:
                        return self.send(403, {"error": str(error)})
                    except KeyError:
                        return self.send(404, {"error": "no such item"})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(200, {})
                if parts == ["api", "automations"]:
                    name, repo, request = (body.get(k) for k in ("name", "repo", "request"))
                    minutes = EVERY.get(body.get("every"))
                    if not (isinstance(name, str) and name.strip() and isinstance(request, str) and request.strip()
                            and isinstance(repo, str) and is_github_repo(repo.strip()) and repo_ok(repo.strip())
                            and minutes):
                        return self.send(400, {"error": "give a name, a GitHub repository as owner/name, "
                                                        "a request and how often (hour, day or week)"})
                    named = body.get("provider")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    attach = _attached(repo.strip(), body.get("attach"), repo_ok)
                    if attach is None:
                        return self.send(400, {"error": "attach repositories of the same owner, as names"})
                    try:
                        repos.plan(repo.strip(), attach)
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    auto = service.automations.add(person, name.strip(), repo.strip(), request, minutes, time.time(),
                                                   provider=named, review=body.get("review") is True, attach=attach)
                    return self.send(201, {"id": auto})
                if parts[:2] == ["api", "automations"] and len(parts) == 4 and parts[3] == "remove":
                    if not service.automations.remove(person, parts[2]):
                        return self.send(404, {"error": "no such schedule"})
                    return self.send(200, service.automations.list(person))
                if parts == ["api", "tasks"]:
                    repo, request = body.get("repo"), body.get("request")
                    if not (isinstance(repo, str) and isinstance(request, str) and request.strip()
                            and repo.strip() and repo_ok(repo.strip())):
                        return self.send(400, {"error": "give a GitHub repository as owner/name and a request"})
                    named = body.get("provider")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    attach = _attached(repo.strip(), body.get("attach"), repo_ok)
                    if attach is None:
                        return self.send(400, {"error": "attach repositories of the same owner, as names"})
                    items = body.get("items", [])
                    if not (isinstance(items, list) and len(items) <= 20 and all(
                            isinstance(i, dict) and isinstance(i.get("text", i.get("data")), str) for i in items)):
                        return self.send(400, {"error": "items are a short list of texts"})
                    try:
                        return self.send(201, {"id": service.submit(repo.strip(), request, wait=False, items=[
                            {"title": _words(i.get("title", "")), "text": i.get("text"), "data": _data(i),
                             "name": i["name"] if isinstance(i.get("name"), str) else None} for i in items],
                                                                    creator=person, provider=named,
                                                                    review=body.get("review") is True,
                                                                    ask=body.get("ask") is True, attach=attach)})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                if parts[:2] == ["api", "tasks"] and len(parts) == 4 and parts[3] == "context" and service.context:
                    try:
                        service.add_task_context(parts[2], _words(body.get("title", "")), body.get("text"), person,
                                                 name=body.get("name") if isinstance(body.get("name"), str) else None,
                                                 data=_data(body))
                    except PermissionError as error:
                        return self.send(403, {"error": str(error)})
                    except KeyError:
                        return self.send(404, {"error": "no such Task"})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(201, service.context.items(task_scope(parts[2]), person))
                if parts[:2] == ["api", "tasks"] and len(parts) == 4 and parts[3] in ("follow-up", "resume", "stop", "message",
                                                                              "switch-provider", "approve", "mode", "review", "browser",
                                                                              "file", "sandbox", "push-edits", "reload"):
                    task = service.task(parts[2])
                    if task["creator"] != person:
                        return self.send(403, {"error": "only the person who created a Task can control it"})
                    if parts[3] == "file":
                        path, content, version = (_words(body.get(k)) for k in ("path", "content", "version"))
                        return self.live(200, lambda: service.save_file(parts[2], person, path, content, version))
                    if parts[3] == "sandbox":
                        return self.live(200, lambda: {"notes": service.start_sandbox(parts[2], person)})
                    if parts[3] == "push-edits":
                        version = _words(body.get("version"))
                        return self.live(200, lambda: service.push_hand_edits(parts[2], person, version) or {})
                    if parts[3] == "reload":
                        return self.live(200, lambda: service.browser_reload(parts[2], person) or {})
                    if parts[3] == "stop":
                        service.stop(parts[2])
                    elif parts[3] == "message":
                        service.message(parts[2], _words(body.get("text")))
                    elif parts[3] == "mode":
                        service.set_mode(parts[2], _words(body.get("mode")))
                    elif parts[3] == "review":
                        service.review(parts[2], _words(body.get("path")), _words(body.get("decision")))
                    elif parts[3] == "browser":
                        service.take_over(parts[2], body.get("control") == "person")
                    elif parts[3] == "approve":
                        service.approve(parts[2], body.get("allow") is True)
                    elif parts[3] == "switch-provider":
                        name = _words(body.get("name"))
                        if not (service.providers and any(p["name"] == name for p in service.providers.names(person))):
                            return self.send(400, {"error": "choose one of your Providers"})
                        service.switch_provider(parts[2], name)
                    elif parts[3] == "resume":
                        service.resume(parts[2], wait=False)
                    else:
                        service.follow_up(parts[2], _words(body.get("message")), wait=False)
                    return self.send(202, {"id": parts[2]})
            except KeyError:
                return self.send(404, {"error": "no such Task"})
            except ValueError as error:
                return self.send(409, {"error": str(error)})
            except Exception:  # the thread must answer, and details stay out of the reply
                return self.send(500, {"error": "that could not be done"})
            self.send(404, {"error": "not found"})

    return _Server((host, port), Handler)
