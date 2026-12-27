"""The web app: one page and a small JSON API. Identity is the person a signed-in session belongs to (see auth.py).

Serve only on this machine and put HTTPS in front of it (Caddy, in deploy/): no other way in may reach this port.
"""
import base64
import hashlib
import html
import json
import http.client
import http.cookies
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

from . import alerts as alerting, auth, host_insights, insights, repos
from .people import People
from .projects import MAX_GOAL, MAX_REPOS
from .automations import EVERY
from .connectors import ConnectorError
from .context import BINARY, LOCK_FILES, SKIP_DIRS, TEXT_NAMES, TEXT_TYPES, task_scope

COOKIE = "session"
_STATIC = Path(__file__).parent / "static"
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_BIG = ("patch", "image")
MAX_UPLOAD = 50_000_000
# Next.js puts small inline scripts and styles in the page; everything the page shows comes from the API as text
_CSP = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'"


# the pages the server draws itself (sign-in, refusals): the app's own palette and type, so a visitor sees one product
_PAGE_CSS = """
:root{color-scheme:dark;--ground:#262624;--raised:#383835;--line:#41413d;--ink:#f0eee6;--dim:#bab8ae;--faint:#908e86;--accent:#d97757;--side:#1f1e1d}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:1.5rem;background:var(--ground);color:var(--ink);
font:14px/1.5 Inter,ui-sans-serif,system-ui,sans-serif;-webkit-font-smoothing:antialiased}
main{width:100%;max-width:22rem}
h1{margin:0 0 .5rem;font:400 44px/1 "Canela Condensed","Iowan Old Style",Georgia,serif;letter-spacing:-.01em}
p{margin:0 0 1.25rem;color:var(--dim);text-wrap:pretty}
.row{display:flex;flex-direction:column;gap:.5rem}
.sep{margin:1.5rem 0 .6rem;color:var(--faint);font-size:12.5px}
button,.btn{display:flex;align-items:center;justify-content:center;gap:.6rem;width:100%;height:2.5rem;border-radius:.75rem;border:1px solid var(--line);
background:var(--raised);color:var(--ink);font:inherit;font-weight:500;text-decoration:none;cursor:pointer;transition:background-color .12s,filter .12s}
button:hover,.btn:hover{filter:brightness(1.12)}
.primary{background:var(--accent);border-color:var(--accent);color:var(--side)}
a{color:var(--accent)}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
::selection{background:#d9775744}
@media (prefers-reduced-motion:reduce){*{transition:none!important}}
"""
_GITHUB_MARK = ('<svg width="18" height="18" viewBox="0 0 16 16" fill="currentColor" aria-hidden="true"><path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 '
                '2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52'
                '-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15'
                '-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27s1.36.09 2 .27c1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12'
                '.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.01 8.01 0 0 0 16 8c0-4.42-3.58-8-8-8z"/></svg>')


def _document(title, text, extra=""):
    """One small page in the app's look: the name, a line of words, and what to do next."""
    return (f"<!doctype html><html lang=en><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title><style>{_PAGE_CSS}</style><main><h1>Turing</h1>"
            f"<p>{html.escape(text)}</p>{extra}</main>").encode()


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


def make_server(service, host="127.0.0.1", port=8080, repo_ok=None, public_url=None,
                sessions=None, github=None, dev_login=False, people=None, tokens=None):
    """`github`: an auth.GitHubSignIn. `dev_login`: sign in as made-up people, for a laptop only (never off this machine)."""
    if dev_login and host != "127.0.0.1":
        raise ValueError("--dev-login lets anyone be anybody: serve on 127.0.0.1 only")
    sessions = sessions or auth.Sessions()
    people = people or People()
    if repo_ok is None:
        # this person's own token must be able to read it (a different token may not)
        repo_ok = lambda repo, person: is_github_repo(repo) and service.github.as_(person).readable(repo)
    callback_url = public_url.rstrip("/") + "/oauth/callback" if public_url else None
    secure = "; Secure" if (public_url or "").startswith("https://") else ""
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
            if not self.sees(person, task_id):
                return self.send(404, {"error": "no such Task"})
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
            skip = {"host", "cookie", "authorization", "origin", "content-length"}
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
            if not self.sees(person, task_id):
                return self.send(404, {"error": "no such Task"})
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

        def token(self):
            cookie = http.cookies.SimpleCookie()
            with suppress(http.cookies.CookieError):
                cookie.load(self.headers.get("Cookie", ""))
            return cookie[COOKIE].value if COOKIE in cookie else None

        def who(self):
            person = sessions.person(self.token())
            if not person:
                self.send(401, {"error": "sign in first", "sign_in": "/auth/signin"})
            return person

        def go(self, where, *cookies):
            self.send_response(302 if self.command == "GET" else 303)
            self.send_header("Location", where)
            for cookie in cookies:
                self.send_header("Set-Cookie", cookie)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()

        def cookie(self, token, age):
            return f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={age}{secure}"

        def page(self, status, text, extra="", title="Sign in"):
            self.send(status, _document(title, text, extra), "text/html; charset=utf-8")

        def signin(self):
            extra = ""
            if github:
                extra += f'<form action="/auth/login" class="row"><button class="primary">{_GITHUB_MARK}Sign in with GitHub</button></form>'
            if dev_login:
                extra += ('<p class="sep">Dev login, this machine only</p><form method="post" action="/auth/dev" class="row">'
                          + "".join(f'<button name="as" value="{n}">{n}</button>' for n in auth.DEV_PEOPLE) + "</form>")
            if not extra:
                return self.page(503, "Sign-in is not set up on this Host: set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET (see the README).")
            self.page(200, "Give an agent a task; it opens a pull request.", extra)

        def enter(self, login, emails, token=None):
            if not people.admit(login, emails):
                insights.record("signin", "failure", 0, "error", "not_invited")
                return self.page(403, "You have not been invited. Ask a teammate to invite the email address of your GitHub "
                                      "account, then sign in again.", '<a class="btn" href="/auth/signin">Back to sign in</a>')
            if token and tokens:
                tokens.set(login, token)  # replaces the one before: signing in again is how a revoked token is fixed
            self.go("/", self.cookie(sessions.start(login), auth.SESSION_SECONDS))

        def sees(self, person, task_id):
            """The Task, if this person may watch it (its Owner, or someone its Owner invited); None if not, as if it did not exist."""
            try:
                task = service.task(task_id)
            except KeyError:
                return None
            if task["kind"] == "coordinator":  # reached through its Project, never as a Task
                return None
            return task if people.can_watch(person, task["creator"]) else None

        def auth_route(self, url):
            """The pages that work without being signed in. True if the request was one of them."""
            path = url.path
            if path == "/auth/signin" and self.command == "GET":
                return self.signin() or True
            if path == "/auth/login" and self.command == "GET" and github:
                return self.go(github.start()) or True
            if path == "/auth/callback" and self.command == "GET" and github:
                query = urllib.parse.parse_qs(url.query)
                first = lambda key: (query.get(key) or [None])[0]
                if first("error"):
                    insights.record("signin", "failure", 0, "error", "github_error")
                    return self.page(400, "GitHub did not sign you in.", '<a class="btn" href="/auth/signin">Try again</a>') or True
                try:
                    found = github.finish(first("state"), first("code"))
                except auth.SignInError as error:
                    insights.record("signin", "failure", 0, "error", error.kind)
                    return self.page(400, str(error), '<a class="btn" href="/auth/signin">Try again</a>') or True
                return self.enter(found["login"], found["emails"], found["token"]) or True
            if path == "/auth/dev" and self.command == "POST" and dev_login:
                length = self.headers.get("Content-Length") or "0"
                form = urllib.parse.parse_qs(self.rfile.read(int(length) if length.isdigit() and int(length) < 1000 else 0).decode())
                name = (form.get("as") or [""])[0]
                if name not in auth.DEV_PEOPLE:
                    insights.record("signin", "failure", 0, "error", "unknown_person")
                    return self.page(400, "Choose one of the people listed.", '<a class="btn" href="/auth/signin">Back to sign in</a>') or True
                return self.enter(name, [auth.dev_email(name)]) or True
            if path == "/auth/logout" and self.command == "POST":
                sessions.end(self.token())
                return self.go("/auth/signin", self.cookie("", 0)) or True
            return False

        def same_site(self):
            """A page of another site could otherwise act for a signed-in person with a form post."""
            origin = self.headers.get("Origin")
            return not (origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"))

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

        def oauth_callback(self, service, person, query):
            """Where the server's sign-in page sends the person's browser back to: only the person who started it."""
            def page(status, text):
                return self.send(status, _document("Connector", text, '<a class="btn primary" href="/">Back to Turing</a>'),
                                 "text/html; charset=utf-8")

            if not service.connectors:
                return page(404, "This Host has no Connectors.")
            first = lambda key: (query.get(key) or [None])[0]
            try:
                service.connectors.finish_oauth(first("state") or "", first("code"), person, first("error"))
            except PermissionError as error:
                return page(403, str(error))
            except ConnectorError as error:
                return page(400, str(error))
            return page(200, "Connected.")

        def connector_route(self, service, parts, body, person, repo_ok):
            """Add, check or remove a Connector, or let the Host owner allow private addresses."""
            registry = service.connectors
            try:
                if parts == ["api", "connectors", "private"]:
                    registry.set_allow_private(body.get("allow") is True, person)
                    return self.send(200, {"allow_private": registry.allow_private()})
                if parts == ["api", "connectors"]:
                    repo = _words(body.get("repo"))
                    if not repo_ok(repo, person) or repo.startswith("task:"):
                        return self.send(400, {"error": "give a GitHub repository as owner/name"})
                    if body.get("acknowledged") is not True:
                        return self.send(400, {"error": "confirm that your team's Tasks will act with your login"})
                    if body.get("oauth") is True:  # the person's browser goes on to the server's sign-in page
                        sign_in = registry.begin_oauth(repo, _words(body.get("name")), _words(body.get("url")), person, callback_url,
                                                       _words(body.get("client_id") or ""), _words(body.get("client_secret") or ""))
                        return self.send(200, {"authorize": sign_in})
                    service.add_connector(repo, _words(body.get("name")), _words(body.get("url")), _words(body.get("token")), person)
                    return self.send(201, {"connectors": registry.list(repo, person)})
                if parts[3] == "remove":
                    service.remove_connector(int(parts[2]), person)
                    return self.send(200, {})
                if parts[3] == "reconnect":
                    if registry.list_one_is_oauth(int(parts[2])):
                        return self.send(200, {"authorize": registry.begin_oauth(
                            None, None, None, person, callback_url, _words(body.get("client_id") or ""),
                            _words(body.get("client_secret") or ""), connector=int(parts[2]))})
                    registry.reconnect_token(int(parts[2]), _words(body.get("token")), person)
                    return self.send(200, {})
                if parts[3] == "allow":
                    registry.allow(int(parts[2]), _words(body.get("tool")), body.get("allow") is True, person)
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

        def project_route(self, parts, body, person):
            """Create a Project, or change one of your own."""
            found = None
            if len(parts) == 3:
                found = service.projects.get(parts[2])
                if not found or not people.can_watch(person, found["creator"]):
                    return self.send(404, {"error": "no such Project"})
                if found["creator"] != person:
                    return self.send(403, {"error": "only the person who created a Project can change it"})
            listed = body.get("repos")
            if listed is not None:
                if not (isinstance(listed, list) and len(listed) <= MAX_REPOS
                        and all(isinstance(r, str) and repo_ok(r.strip(), person) for r in listed)):
                    return self.send(400, {"error": "give GitHub repositories you can read, as owner/name"})
                listed = [r.strip() for r in listed]
            archived = body.get("archived")
            if archived is not None and not isinstance(archived, bool):
                return self.send(400, {"error": "archived is true or false"})
            try:
                if found:
                    service.projects.change(parts[2], body.get("goal"), listed, archived)
                    return self.send(200, {"id": parts[2]})
                return self.send(201, {"id": service.projects.add(person, body.get("goal"), listed)})
            except ValueError as error:
                return self.send(400, {"error": str(error)})

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            parts = url.path.strip("/").split("/")
            if self.auth_route(url):
                return
            if (url.path == "/" or parts[0] == "tasks") and not sessions.person(self.token()):
                return self.go("/auth/signin")  # a page asks the person to sign in; the API only says 401
            person = self.who()
            if not person:
                return
            if parts == ["api", "me"]:
                return self.send(200, {"person": person, "admin": people.is_admin(person)})
            if parts[:2] == ["api", "insights"] and len(parts) <= 3:  # the Host's figures: its Admins' alone, and no one is told they exist
                store = insights.current()
                if not people.is_admin(person) or not store:
                    return self.send(404, {"error": "not found"})
                asked = urllib.parse.parse_qs(url.query).get("days", ["7"])[0]
                days = min(max(int(asked), 1), insights.DAILY_DAYS) if asked.isdigit() else 7
                now = time.time()
                if parts[2:] == ["export.csv"]:
                    data = host_insights.export(store, now, days).encode()
                    self.send_response(200)
                    for name, value in (("Content-Type", "text/csv; charset=utf-8"), ("Content-Length", str(len(data))),
                                        ("Content-Disposition", 'attachment; filename="host-insights.csv"'),
                                        ("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-store")):
                        self.send_header(name, value)
                    self.end_headers()
                    return self.wfile.write(data)
                if parts[2:] == ["failures"]:  # every group, with no Task to open: the Admin sees why, not whose work
                    return self.send(200, service.failures.groups() if service.failures else [])
                if len(parts) == 2:
                    return self.send(200, host_insights.summary(store, people, service.prices, now, days))
            if parts == ["api", "failures"]:  # this person's own, wherever they happened
                return self.send(200, service.failures.groups(person) if service.failures else [])
            if parts == ["api", "invites"]:
                return self.send(200, {"invited": people.invited(person), "invited_me": people.invited_me(person)})
            if self.path.startswith(("/editor/", "/browser/")) and len(parts) >= 2:
                return self.editor(person, parts, url)
            if len(parts) == 3 and parts[0] == "terminal" and parts[2] == "ws":
                return self.terminal(person, parts[1])
            if url.path == "/oauth/callback":
                return self.oauth_callback(service, person, urllib.parse.parse_qs(url.query))
            if url.path == "/" or parts[0] == "tasks":  # the page routes by itself, from the hash
                return self.send(200, (_STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if parts[0] != "api":
                return self.asset(parts)
            if parts == ["api", "risky"]:
                return self.send(200, service.risky.get(person) if service.risky else [])
            if parts in (["api", "repos"], ["api", "branches"]):  # what the composer offers to pick from
                try:
                    if parts[1] == "repos":
                        return self.send(200, service.github.as_(person).repositories(
                            urllib.parse.parse_qs(url.query).get("q", [""])[0]))
                    repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                    if not repo_ok(repo, person):
                        return self.send(400, {"error": "give a GitHub repository as owner/name"})
                    return self.send(200, service.github.as_(person).branches(repo))
                except Exception as error:  # GitHub away, or no token: the composer lets the person type
                    return self.send(502, {"error": f"GitHub could not be asked: {error}"[:300]})
            if parts == ["api", "providers"]:
                return self.send(200, service.providers.names(person) if service.providers else [])
            if parts == ["api", "prices"] and service.prices and service.providers:  # per million tokens, estimates
                return self.send(200, [{"provider": p["name"], "model": p["model"],
                                        "price": service.prices.price(person, p["model"])}
                                       for p in service.providers.names(person)])
            if parts == ["api", "alerts"] and service.alerts:
                admin = people.is_admin(person)
                return self.send(200, {"rules": service.alerts.rules(person), "hook": service.alerts.has_hook(person),
                                       "host": {"rules": service.alerts.rules(), "hook": bool(service.alerts.admin_hook)} if admin else None})
            if parts == ["api", "automations"]:
                return self.send(200, service.automations.list(person))
            if parts == ["api", "context", "usage"] and service.context:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                if not repo_ok(repo, person) or repo.startswith("task:"):
                    return self.send(200, {})
                return self.send(200, {"caps": service.context.caps(), "usage": service.context.usage(repo),
                                       "rules": {"skip_dirs": sorted(SKIP_DIRS), "types": sorted(TEXT_TYPES),
                                                 "names": sorted(TEXT_NAMES | LOCK_FILES), "binary": sorted(BINARY)},
                                       "owner": person is not None and person == service.context.owner})
            if parts == ["api", "connectors"] and service.connectors:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                return self.send(200, {
                    "connectors": service.connectors.list(repo, person) if repo_ok(repo, person) and not repo.startswith("task:") else [],
                    "allow_private": service.connectors.allow_private(),
                    "owner": person is not None and person == service.connectors.owner})
            if parts[:2] == ["api", "connectors"] and len(parts) == 4 and parts[2].isdigit() and parts[3] == "calls" \
                    and service.connectors:
                try:
                    return self.send(200, service.connectors.history(int(parts[2]), person))
                except PermissionError as error:
                    return self.send(403, {"error": str(error)})
                except KeyError:
                    return self.send(404, {"error": "no such Connector"})
            if parts == ["api", "findings"] and service.context:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                return self.send(200, service.findings(repo, person) if repo_ok(repo, person) and not repo.startswith("task:") else [])
            if parts == ["api", "context"] and service.context:
                repo = urllib.parse.parse_qs(url.query).get("repo", [""])[0]
                return self.send(200, service.context.items(repo, person) if repo_ok(repo, person) and not repo.startswith("task:") else [])
            if parts == ["api", "projects"]:
                return self.send(200, [{**p, "mine": p["creator"] == person} for p in service.projects.list()
                                       if people.can_watch(person, p["creator"])])
            if parts[:2] == ["api", "projects"] and len(parts) == 4 and parts[3] == "events":
                found = service.projects.get(parts[2])
                if not found or not people.can_watch(person, found["creator"]):
                    return self.send(404, {"error": "no such Project"})
                seen = urllib.parse.parse_qs(url.query).get("after", ["0"])[0]
                events = service.events(f"project-{parts[2]}")[int(seen) if seen.isdigit() else 0:]
                return self.send(200, [_public(e) for e in events])
            if parts[:2] == ["api", "projects"] and len(parts) == 3:
                found = service.projects.get(parts[2])
                if not found or not people.can_watch(person, found["creator"]):
                    return self.send(404, {"error": "no such Project"})
                shown, mine = service.project(parts[2]), found["creator"] == person
                if not mine:  # cost is the Owner's alone, as for a Task's insights
                    del shown["usd"], shown["unpriced"]
                return self.send(200, {**shown, "mine": mine})
            if parts[:2] == ["api", "tasks"] and len(parts) == 2:
                return self.send(200, [t for t in service.tasks() if people.can_watch(person, t["creator"])])
            if parts[:2] == ["api", "tasks"] and len(parts) in (3, 4):
                task = self.sees(person, parts[2])
                if not task:
                    return self.send(404, {"error": "no such Task"})
                if len(parts) == 3:
                    return self.send(200, {**task, "mine": task["creator"] == person, "editor": task["creator"] == person and service.has_editor(parts[2]),
                                           "watch": task["creator"] == person and service.has_viewer(parts[2])})
                if parts[3] == "branches":
                    try:
                        return self.send(200, service.branch_graph(parts[2]))
                    except Exception as error:  # GitHub away, or the repository gone: the pane says so
                        return self.send(502, {"error": f"the branches could not be read: {error}"[:300]})
                if parts[3] == "usage":
                    return self.send(200, service.context_use(parts[2]))
                if parts[3] == "insights":  # cost and figures are the Owner's alone; a watcher is told nothing of them
                    if task["creator"] != person:
                        return self.send(404, {"error": "no such Task"})
                    failed = [g for g in service.failures.groups(person) if g["task_id"] == parts[2]] if service.failures else []
                    return self.send(200, {**service.figures(parts[2]), "failures": failed})
                if parts[3] == "context" and service.context:
                    return self.send(200, service.context.items(task_scope(parts[2]), person)
                                     if task["creator"] == person else [])
                if parts[3] in ("files", "file", "edits", "address"):
                    where = urllib.parse.parse_qs(url.query).get("path", [""])[0]
                    return self.live(200, lambda: service.list_files(parts[2], person, where) if parts[3] == "files"
                                     else service.read_file(parts[2], person, where) if parts[3] == "file"
                                     else service.hand_edits(parts[2], person) if parts[3] == "edits"
                                     else {"url": service.browser_address(parts[2], person)})
                if parts[3] == "jobs":  # open to whoever may read the events, which hold the same output once it ends
                    return self.send(200, service.background(parts[2]))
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
            if not self.same_site():
                return self.send(403, {"error": "another site may not act for you"})
            if self.auth_route(urllib.parse.urlsplit(self.path)):
                return
            person = self.who()
            if not person:
                return
            parts = self.path.split("?")[0].strip("/").split("/")
            if self.path.startswith(("/editor/", "/browser/")) and len(parts) >= 2:
                return self.editor(person, parts, urllib.parse.urlsplit(self.path))
            if self.command != "POST":
                return self.send(405, {"error": "not allowed"})
            if parts[:2] == ["api", "invites"] and len(parts) <= 3:
                length = self.headers.get("Content-Length") or "0"
                try:
                    email = json.loads(self.rfile.read(int(length)) if length.isdigit() and int(length) < 10_000 else b"{}").get("email")
                    if parts == ["api", "invites"]:
                        people.invite(person, _words(email))
                    elif parts[2:] == ["remove"]:
                        people.uninvite(person, _words(email))
                    else:
                        return self.send(404, {"error": "no such route"})
                except (ValueError, AttributeError) as error:
                    return self.send(400, {"error": str(error)})
                return self.send(201, {"invited": people.invited(person), "invited_me": people.invited_me(person)})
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
                    if service.prices:
                        service.prices.ensure_later(_words(body.get("model")))
                    return self.send(201, service.providers.names(person))
                if parts[:2] == ["api", "alerts"] and len(parts) == 3 and service.alerts:
                    alerts, admin = service.alerts, people.is_admin(person)
                    try:
                        if parts[2] == "rule":
                            host = body.get("id") in alerting.RULES and alerting.RULES[body["id"]]["audience"] == "admin"
                            if host and not admin:
                                return self.send(404, {"error": "not found"})
                            alerts.set_rule(body.get("id"), None if host else person, body.get("enabled"), body.get("level"), body.get("window"))
                        elif parts[2] == "hook":
                            alerts.set_hook(person, body.get("hook"))
                        elif parts[2] == "test":
                            if body.get("host") and not admin:
                                return self.send(404, {"error": "not found"})
                            alerts.test(None if body.get("host") else person)
                        else:
                            return self.send(404, {"error": "no such route"})
                    except (ValueError, TypeError) as error:
                        return self.send(400, {"error": str(error)})
                    except RuntimeError as error:  # Slack did not take it
                        return self.send(502, {"error": str(error)})
                    return self.send(200, {"rules": alerts.rules(person), "hook": alerts.has_hook(person),
                                           "host": {"rules": alerts.rules(), "hook": bool(alerts.admin_hook)} if admin else None})
                if parts in (["api", "prices"], ["api", "prices", "clear"]) and service.prices and service.providers:
                    model = body.get("model")
                    if not any(p["model"] == model for p in service.providers.names(person)):
                        return self.send(400, {"error": "name the model of one of your Providers"})
                    try:
                        if parts[-1] == "clear":
                            service.prices.clear(person, model)
                        else:
                            service.prices.set(person, model, body.get("input"), body.get("output"), body.get("cached"))
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(200, service.prices.price(person, model) or {})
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
                    if not repo_ok(repo, person) or repo.startswith("task:"):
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
                    if not repo_ok(repo, person) or repo.startswith("task:"):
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
                            and isinstance(repo, str) and is_github_repo(repo.strip()) and repo_ok(repo.strip(), person)
                            and minutes):
                        return self.send(400, {"error": "give a name, a GitHub repository as owner/name, "
                                                        "a request and how often (hour, day or week)"})
                    named = body.get("provider")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    attach = _attached(repo.strip(), body.get("attach"), lambda f: repo_ok(f, person))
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
                if parts[:2] == ["api", "projects"] and len(parts) == 4 and parts[3] == "say":
                    found = service.projects.get(parts[2])
                    if not found or not people.can_watch(person, found["creator"]):
                        return self.send(404, {"error": "no such Project"})
                    if found["creator"] != person:
                        return self.send(403, {"error": "only the person who created a Project can talk to its Coordinator"})
                    named = body.get("provider")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    try:
                        service.say(parts[2], person, body.get("text"), provider=named, wait=False)
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(202, {})
                if parts[:2] == ["api", "projects"] and len(parts) == 4 and parts[3] == "decide":
                    found = service.projects.get(parts[2])
                    if not found or not people.can_watch(person, found["creator"]):
                        return self.send(404, {"error": "no such Project"})
                    if found["creator"] != person:
                        return self.send(403, {"error": "only the person who created a Project can approve its Tasks"})
                    named, decisions = body.get("provider"), body.get("decisions")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    if not (isinstance(decisions, list) and len(decisions) <= 100 and all(
                            isinstance(d, dict) and isinstance(d.get("id"), str) and isinstance(d.get("approve"), bool)
                            and all(isinstance(d.get(k, ""), str) and len(d.get(k, "")) <= MAX_GOAL for k in ("brief", "track"))
                            for d in decisions)):
                        return self.send(400, {"error": "say which proposals to start and which to decline"})
                    try:
                        return self.send(201, service.decide(parts[2], person, decisions, provider=named))
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                if parts[:2] == ["api", "projects"] and len(parts) == 4 and parts[3] in ("ready", "update"):
                    found = service.projects.get(parts[2])
                    if not found or not people.can_watch(person, found["creator"]):
                        return self.send(404, {"error": "no such Project"})
                    if found["creator"] != person:
                        return self.send(403, {"error": "only the person who created a Project can mark a Track ready"})
                    try:
                        act = service.ready_track if parts[3] == "ready" else service.update_track
                        return self.send(200, act(parts[2], person, body.get("track")))
                    except ValueError as error:
                        return self.send(409, {"error": str(error)})
                if parts[:2] == ["api", "projects"] and len(parts) <= 3:
                    return self.project_route(parts, body, person)
                if parts == ["api", "tasks"]:
                    repo, request = body.get("repo"), body.get("request")
                    if not (isinstance(repo, str) and isinstance(request, str) and request.strip()
                            and repo.strip() and repo_ok(repo.strip(), person)):
                        return self.send(400, {"error": "give a GitHub repository as owner/name and a request"})
                    named = body.get("provider")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    attach = _attached(repo.strip(), body.get("attach"), lambda f: repo_ok(f, person))
                    if attach is None:
                        return self.send(400, {"error": "attach repositories of the same owner, as names"})
                    project = body.get("project") or None
                    if project is not None and not isinstance(project, str):
                        return self.send(400, {"error": "name the Project"})
                    track = body.get("track") or None
                    if track is not None and not isinstance(track, str):
                        return self.send(400, {"error": "name the Track"})
                    needs = body.get("needs") or []
                    if not (isinstance(needs, list) and len(needs) <= 20 and all(isinstance(n, str) for n in needs)):
                        return self.send(400, {"error": "name the Tasks to wait for"})
                    from_branch = body.get("from_branch") or None
                    if from_branch is not None and not isinstance(from_branch, str):
                        return self.send(400, {"error": "name the branch to start from"})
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
                                                                    ask=body.get("ask") is True, attach=attach,
                                                                    from_branch=from_branch and from_branch.strip(),
                                                                    direct=body.get("direct") is True,
                                                                    project=project, track=track, needs=needs)})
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
                                                                              "file", "sandbox", "push-edits", "reload", "jobs",
                                                                              "delete", "restore", "retry", "drop"):
                    task = self.sees(person, parts[2])
                    if not task:
                        return self.send(404, {"error": "no such Task"})
                    if task["creator"] != person:
                        return self.send(403, {"error": "only the person who created a Task can control it"})
                    if task["deleted"] and parts[3] != "restore":
                        return self.send(409, {"error": "this Task is in the trash: restore it first"})
                    if parts[3] in ("delete", "restore"):
                        service.trash(parts[2], parts[3] == "delete")
                    elif parts[3] == "file":
                        path, content, version = (_words(body.get(k)) for k in ("path", "content", "version"))
                        return self.live(200, lambda: service.save_file(parts[2], person, path, content, version))
                    elif parts[3] == "sandbox":
                        return self.live(200, lambda: {"notes": service.start_sandbox(parts[2], person)})
                    elif parts[3] == "push-edits":
                        version = _words(body.get("version"))
                        return self.live(200, lambda: service.push_hand_edits(parts[2], person, version) or {})
                    elif parts[3] == "reload":
                        return self.live(200, lambda: service.browser_reload(parts[2], person) or {})
                    elif parts[3] == "retry":
                        service.retry(parts[2], wait=False)
                    elif parts[3] == "drop":
                        service.drop(parts[2])
                    elif parts[3] == "stop":
                        service.stop(parts[2])
                    elif parts[3] == "jobs":
                        if type(body.get("stop")) is not int:
                            return self.send(400, {"error": "say which command to stop"})
                        service.stop_job(parts[2], body["stop"])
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

    server = _Server((host, port), Handler)
    server.sessions, server.people = sessions, people  # for tests and for whoever starts the server
    return server
