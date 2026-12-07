"""The web app: one page and a small JSON API. Identity is whoever Tailscale says is on the other end.

Serve only on this machine and let `tailscale serve` put it on the tailnet: it adds the
Tailscale-User-Login header, and no other way in may reach this port.
"""
import json
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

IDENTITY = "Tailscale-User-Login"
_STATIC = Path(__file__).parent / "static"
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_BIG = ("patch",)


def is_github_repo(repo):
    # anything else could be a path on this machine, which the Sandbox would be given
    return bool(_REPO.fullmatch(repo)) and not repo.startswith(".") and ".." not in repo


def _public(event):
    # whole patches are far too big to stream
    return {("patch_size" if k in _BIG else k): (len(v) if k in _BIG else v) for k, v in event.items()}


def _words(value):
    if not isinstance(value, str):
        raise ValueError("send the words as text")
    return value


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
            self.send_header("Content-Security-Policy", "default-src 'self'")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def who(self):
            # dev_user: for trying the app on this machine without Tailscale; everyone is then that person
            person = (self.headers.get(IDENTITY) or dev_user or "").strip()
            if not person:
                self.send(401, {"error": "open this through Tailscale: no identity was given"})
            return person

        def do_GET(self):
            person = self.who()
            if not person:
                return
            url = urllib.parse.urlsplit(self.path)
            parts = url.path.strip("/").split("/")
            if url.path == "/" or parts[0] == "tasks":
                return self.send(200, (_STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if url.path == "/app.css":
                return self.send(200, (_STATIC / "app.css").read_bytes(), "text/css; charset=utf-8")
            if url.path == "/app.js":
                return self.send(200, (_STATIC / "app.js").read_bytes(), "text/javascript; charset=utf-8")
            if parts == ["api", "risky"]:
                return self.send(200, service.risky.get(person) if service.risky else [])
            if parts == ["api", "providers"]:
                return self.send(200, service.providers.names(person) if service.providers else [])
            if parts[:2] == ["api", "tasks"] and len(parts) == 2:
                return self.send(200, service.tasks())
            if parts[:2] == ["api", "tasks"] and len(parts) in (3, 4):
                try:
                    task = service.task(parts[2])
                except KeyError:
                    return self.send(404, {"error": "no such Task"})
                if len(parts) == 3:
                    return self.send(200, task)
                if parts[3] == "events":
                    seen = urllib.parse.parse_qs(url.query).get("after", ["0"])[0]
                    after = int(seen) if seen.isdigit() else 0
                    return self.send(200, [_public(e) for e in service.events(parts[2])[after:]])
            self.send(404, {"error": "not found"})

        def do_POST(self):
            person = self.who()
            if not person:
                return
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlsplit(origin).netloc != self.headers.get("Host"):
                return self.send(403, {"error": "another site may not act for you"})
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                return self.send(415, {"error": "send JSON"})
            try:
                body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 1_000_000)))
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
                            base_url=_words(body.get("base_url", "")))
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                    return self.send(201, service.providers.names(person))
                if parts[:2] == ["api", "providers"] and len(parts) == 4 and parts[3] == "remove" \
                        and service.providers:
                    service.providers.remove(person, urllib.parse.unquote(parts[2]))
                    return self.send(200, service.providers.names(person))
                if parts == ["api", "tasks"]:
                    repo, request = body.get("repo"), body.get("request")
                    if not (isinstance(repo, str) and isinstance(request, str) and request.strip()
                            and repo.strip() and repo_ok(repo.strip())):
                        return self.send(400, {"error": "give a GitHub repository as owner/name and a request"})
                    named = body.get("provider")
                    if service.providers and not isinstance(named, str):
                        return self.send(400, {"error": "choose one of your Providers"})
                    try:
                        return self.send(201, {"id": service.submit(repo.strip(), request, wait=False,
                                                                    creator=person, provider=named)})
                    except ValueError as error:
                        return self.send(400, {"error": str(error)})
                if parts[:2] == ["api", "tasks"] and len(parts) == 4 and parts[3] in ("follow-up", "resume", "stop", "message",
                                                                              "switch-provider", "approve"):
                    task = service.task(parts[2])
                    if task["creator"] != person:
                        return self.send(403, {"error": "only the person who created a Task can control it"})
                    if parts[3] == "stop":
                        service.stop(parts[2])
                    elif parts[3] == "message":
                        service.message(parts[2], _words(body.get("text")))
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

    return ThreadingHTTPServer((host, port), Handler)
