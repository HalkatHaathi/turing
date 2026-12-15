"""Connectors: a repository's links to remote MCP servers (streamable HTTP), called from the Host with a bearer
token that one person gave. The whole team's Tasks on the repository act with that login, so every call waits for
the Task creator's approval (see loop.py), and the person is warned when connecting.

The token is encrypted with the master key beside the database, as Provider keys are, and is never listed, logged,
sent to a model or put in a Sandbox: calls are made here, on the Host. We run no server code.
"""
import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import socket
import sqlite3
import threading
import time
import urllib.parse
from contextlib import closing

import anyio
import httpx
from cryptography.fernet import Fernet
from mcp import ClientSession
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.exceptions import OAuthFlowError, OAuthTokenError
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata, OAuthToken

from . import insights
from .providers import _master

# these log every address asked for, and an address may carry a secret in its query
for _name in ("httpx", "httpcore", "mcp"):
    logging.getLogger(_name).setLevel(logging.WARNING)

TIMEOUT = 60  # seconds for one connection, list or call
MAX_RESULT = 200_000
RESERVED = {"browser", "core"}
_NAME = re.compile(r"[\w .-]{1,40}")


class ConnectorError(Exception):
    """What went wrong, in words fit for the agent and the person: never containing the token. `status` is what it
    makes of the Connector: 'unreachable', or 'needs reconnecting' when the server refuses the login."""

    def __init__(self, reason, status="unreachable"):
        super().__init__(reason)
        self.status = status


def judge(url, allow_private):
    """Refuse an address that cannot be used: not HTTPS (except to an allowed private address), with a login in it,
    or naming this machine or a private or Tailscale network, which the Host owner may allow. Names are resolved
    first and every address they give is judged. Raises ConnectorError."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("https", "http") or not host:
        raise ConnectorError("give the address of the server, starting https://")
    if parts.username or parts.password:
        raise ConnectorError("the address must not hold a user name or password: give the token separately")
    try:
        found = {ipaddress.ip_address(host)}
    except ValueError:
        try:
            found = {ipaddress.ip_address(info[4][0]) for info in socket.getaddrinfo(host, parts.port or 443, type=socket.SOCK_STREAM)}
        except OSError:
            raise ConnectorError(f"{host} cannot be found") from None
    private = False
    for address in found:
        address = getattr(address, "ipv4_mapped", None) or address
        private = private or not address.is_global  # loopback, private, link-local, Tailscale (100.64/10, fd7a:115c::/48)
    if private and not allow_private:
        raise ConnectorError("this address is on this computer or a private or Tailscale network, which the Host "
                             "owner has not allowed")
    if parts.scheme == "http" and not private:
        raise ConnectorError("a public address must start https://")
    return url


def fingerprint(tool):
    """What a person agreed to when allowing a tool: its name, description and input schema."""
    return hashlib.sha256(json.dumps([tool["name"], tool["description"], tool["input_schema"]], sort_keys=True).encode()).hexdigest()


def slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:24] or "connector"


def shown(url):
    """The address without a query, which may hold a secret."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _leaves(error):
    return [leaf for sub in error.exceptions for leaf in _leaves(sub)] if isinstance(error, BaseExceptionGroup) else [error]


def _why(error, token):
    """(status, reason) for a failure: 'needs reconnecting' when the server refuses the login, else 'unreachable'."""
    leaves = _leaves(error)
    for leaf in leaves:
        if isinstance(leaf, ConnectorError):
            return leaf.status, str(leaf)
        if isinstance(leaf, (OAuthFlowError, OAuthTokenError)):
            return "needs reconnecting", f"the sign-in no longer works: {leaf}"[:300]
        if isinstance(leaf, httpx.HTTPStatusError):
            code = leaf.response.status_code
            if code in (401, 403):
                return "needs reconnecting", f"the server refused the token ({code})"
            if 300 <= code < 400:
                return "unreachable", "the server redirected, and redirects are not followed"
            return "unreachable", f"the server answered {code}"
    leaf = leaves[0]
    reason = f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__
    return "unreachable", (reason.replace(token, "[token]") if token else reason)[:300]


class _Storage:
    """One OAuth Connector's client registration and tokens, kept encrypted (the SDK's TokenStorage)."""

    def __init__(self, registry, connector=None, saved=None):
        self.registry, self.connector = registry, connector
        saved = saved or {}
        self.tokens = OAuthToken(**saved["tokens"]) if saved.get("tokens") else None
        self.client = OAuthClientInformationFull(**saved["client"]) if saved.get("client") else None
        self.expires = saved.get("expires")

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens
        self.expires = time.time() + tokens.expires_in if tokens.expires_in else None
        self.save()

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client):
        self.client = client
        self.save()

    def save(self):
        if self.connector is not None:
            self.registry._execute("INSERT INTO oauth (connector, blob) VALUES (?, ?) ON CONFLICT(connector) DO UPDATE SET blob = ?",
                                   (self.connector,) + (self.registry._fernet.encrypt(self.dump()),) * 2)

    def dump(self):
        return json.dumps({"tokens": self.tokens and self.tokens.model_dump(mode="json", exclude_none=True),
                           "client": self.client and self.client.model_dump(mode="json", exclude_none=True),
                           "expires": self.expires}).encode()


class _Flow:
    """A sign-in in progress: it waits (up to five minutes) for the person's browser to come back with a code."""

    def __init__(self, by):
        self.by, self.url, self.state, self.error, self.connector = by, None, None, None, None
        self.loop = self.future = None
        self.shown, self.done = threading.Event(), threading.Event()


class Registry:
    def __init__(self, path, owner=None):
        self.path, self.owner = f"{path}.connectors", owner
        self._fernet = Fernet(_master(path))
        self._execute("CREATE TABLE IF NOT EXISTS connectors (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, "
                      "name TEXT NOT NULL, url TEXT NOT NULL, token BLOB NOT NULL, added_by TEXT NOT NULL, "
                      "added_at REAL NOT NULL, status TEXT NOT NULL, reason TEXT, checked_at REAL, tools TEXT NOT NULL)")
        self._execute("CREATE TABLE IF NOT EXISTS allowed (connector INTEGER NOT NULL, tool TEXT NOT NULL, "
                      "fingerprint TEXT NOT NULL, PRIMARY KEY (connector, tool))")
        self._execute("CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY AUTOINCREMENT, connector INTEGER NOT NULL, "
                      "tool TEXT NOT NULL, task_id TEXT, creator TEXT, at REAL NOT NULL, unasked INTEGER NOT NULL, outcome TEXT NOT NULL)")
        self._execute("CREATE TABLE IF NOT EXISTS oauth (connector INTEGER PRIMARY KEY, blob BLOB NOT NULL)")
        self._flows = {}
        self._execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value INTEGER NOT NULL)")

    # --- what the Host owner allows
    def allow_private(self):
        return bool(self._execute("SELECT value FROM settings WHERE key = 'allow_private'") and
                    self._execute("SELECT value FROM settings WHERE key = 'allow_private'")[0][0])

    def set_allow_private(self, value, by):
        if not (self.owner and by == self.owner):
            raise PermissionError("only the Host owner may allow private addresses")
        self._execute("INSERT INTO settings (key, value) VALUES ('allow_private', ?) ON CONFLICT(key) DO UPDATE SET value = ?",
                      (int(bool(value)), int(bool(value))))

    # --- the list
    def add(self, repo, name, url, token, by):
        """Connect to the server once; if that works, keep the Connector. ConnectorError says why not."""
        name = self._check_new(repo, name)
        token = (token or "").strip()
        if not token or len(token) > 4_000 or not token.isprintable():
            raise ConnectorError("give the token")
        judge(url, self.allow_private())
        tools = self._connect(url, token, self._list)
        self._execute("INSERT INTO connectors (repo, name, url, token, added_by, added_at, status, checked_at, tools) "
                      "VALUES (?, ?, ?, ?, ?, ?, 'connected', ?, ?)",
                      (repo, name, url, self._fernet.encrypt(token.encode()), by, time.time(), time.time(), json.dumps(tools)))
        return self._execute("SELECT max(id) FROM connectors")[0][0]

    def _check_new(self, repo, name):
        name = (name or "").strip()
        if not _NAME.fullmatch(name) or slug(name) in RESERVED:
            raise ConnectorError("name it with up to 40 letters, digits, spaces, dots or dashes")
        if self._execute("SELECT 1 FROM connectors WHERE repo = ? AND lower(name) = lower(?)", (repo, name)):
            raise ConnectorError(f"{repo} already has a Connector called {name}")
        return name

    def list(self, repo, person=None):
        """The Connectors of a repository as people see them: never the token, nor an address's query."""
        rows = self._execute("SELECT id, name, url, added_by, status, reason, checked_at, tools FROM connectors "
                             "WHERE repo = ? ORDER BY id", (repo,))
        return [{"id": i, "name": n, "url": shown(u), "added_by": by, "status": s, "reason": r, "checked_at": at,
                 "tools": [t["name"] for t in json.loads(tools)],
                 "allowed": [tool for (tool,) in self._execute("SELECT tool FROM allowed WHERE connector = ?", (i,))],
                 "can_remove": person is not None and person in (by, self.owner), "can_allow": person is not None and person == by,
                 "oauth": bool(self._execute("SELECT 1 FROM oauth WHERE connector = ?", (i,)))}
                for i, n, u, by, s, r, at, tools in rows]

    def remove(self, connector, by):
        """The person who connected, or the Host owner. It is gone from the next call, in running Tasks too."""
        row = self._row(connector)
        if by is None or by not in (row["added_by"], self.owner):
            raise PermissionError(f"only {row['added_by']} or the Host owner may remove this Connector")
        self._execute("DELETE FROM connectors WHERE id = ?", (connector,))
        self._execute("DELETE FROM allowed WHERE connector = ?", (connector,))
        self._execute("DELETE FROM oauth WHERE connector = ?", (connector,))
        return row

    # --- signing in with OAuth, and reconnecting
    def begin_oauth(self, repo, name, url, by, redirect_uri, client_id=None, client_secret=None, connector=None):
        """Start a sign-in, or (with `connector`) a reconnection by the person who connected it. Returns the address
        to send the person's browser to. The code comes back through finish_oauth, from that same person."""
        if connector is None:
            self._check_new(repo, name)
        else:
            row = self._row(connector)
            if by != row["added_by"]:
                raise PermissionError(f"only {row['added_by']}, who connected it, may reconnect it")
            repo, url = row["repo"], row["url"]
        judge(url, self.allow_private())
        if not redirect_uri:
            raise ConnectorError("this Host has no public address for the sign-in to come back to (--public-url)")
        storage = _Storage(self, connector)
        if client_id:  # a manual client, for servers that do not register clients themselves
            storage.client = OAuthClientInformationFull(
                client_id=client_id, client_secret=client_secret or None, redirect_uris=[redirect_uri],
                token_endpoint_auth_method="client_secret_post" if client_secret else "none",
                grant_types=["authorization_code", "refresh_token"], response_types=["code"])
        flow = _Flow(by)
        if len(self._flows) > 50:
            raise ConnectorError("too many sign-ins are waiting; try again in a few minutes")

        async def redirect(authorization):
            parts = urllib.parse.urlsplit(authorization)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                raise ConnectorError("the server gave a sign-in address that cannot be used")
            flow.loop, flow.future = asyncio.get_running_loop(), asyncio.get_running_loop().create_future()
            flow.url, flow.state = authorization, urllib.parse.parse_qs(parts.query)["state"][0]
            self._flows[flow.state] = flow
            flow.shown.set()

        async def callback():
            return await asyncio.wait_for(flow.future, 300)

        meta = OAuthClientMetadata(client_name="Cloud Agent", redirect_uris=[redirect_uri], response_types=["code"],
                                   grant_types=["authorization_code", "refresh_token"],
                                   token_endpoint_auth_method="client_secret_post" if client_secret else "none")
        auth = OAuthClientProvider(url, meta, storage, redirect, callback)

        def run():
            try:
                tools = self._connect(url, "", self._list, auth=auth)
                if connector is None:
                    flow.connector = self._execute(
                        "INSERT INTO connectors (repo, name, url, token, added_by, added_at, status, checked_at, tools) "
                        "VALUES (?, ?, ?, ?, ?, ?, 'connected', ?, ?) RETURNING id",
                        (repo, name.strip(), url, self._fernet.encrypt(b""), by, time.time(), time.time(), json.dumps(tools)))[0][0]
                    storage.connector = flow.connector
                else:
                    flow.connector = connector
                    self._execute("UPDATE connectors SET status = 'connected', reason = NULL, checked_at = ?, tools = ? WHERE id = ?",
                                  (time.time(), json.dumps(tools), connector))
                    self._unmark_changed(connector, tools)
                storage.save()
            except ConnectorError as error:
                flow.error = error
            finally:
                self._flows.pop(flow.state, None)
                flow.shown.set()
                flow.done.set()

        threading.Thread(target=run, daemon=True).start()
        flow.shown.wait(30)
        if flow.error or not flow.url:
            raise flow.error or ConnectorError("the server did not ask for a sign-in")
        return flow.url

    def finish_oauth(self, state, code, by, error=None):
        """The person's browser came back. Returns the Connector's number once it is connected."""
        flow = self._flows.get(state)
        if flow is None:
            raise ConnectorError("this sign-in is unknown or has run out of time: start it again")
        if by is None or by != flow.by:
            raise PermissionError("this sign-in was started by someone else")
        if error or not code:
            flow.loop.call_soon_threadsafe(flow.future.set_exception, ConnectorError(f"the sign-in was not completed ({error or 'no code'})"[:200]))
        else:
            flow.loop.call_soon_threadsafe(flow.future.set_result, (code, state))
        flow.done.wait(90)
        if flow.error:
            raise flow.error
        if flow.connector is None:
            raise ConnectorError("the sign-in did not finish")
        return flow.connector

    def reconnect_token(self, connector, token, by):
        """A new token for a token Connector whose old one the server refuses."""
        row = self._row(connector)
        if by != row["added_by"]:
            raise PermissionError(f"only {row['added_by']}, who connected it, may reconnect it")
        token = (token or "").strip()
        if not token or len(token) > 4_000 or not token.isprintable() or self._execute("SELECT 1 FROM oauth WHERE connector = ?", (connector,)):
            raise ConnectorError("give the new token")
        self._tools_with(row, token)
        self._execute("UPDATE connectors SET token = ? WHERE id = ?", (self._fernet.encrypt(token.encode()), connector))

    def _tools_with(self, row, token):
        tools = self._connect(row["url"], token, self._list)
        self._execute("UPDATE connectors SET status = 'connected', reason = NULL, checked_at = ?, tools = ? WHERE id = ?",
                      (time.time(), json.dumps(tools), row["id"]))
        self._unmark_changed(row["id"], tools)

    # --- "allow without asking": only the person who connected, and only for the tool as it was when marked
    def allow(self, connector, tool, allowed, by):
        row = self._row(connector)
        if by != row["added_by"]:
            raise PermissionError(f"only {row['added_by']}, who connected it, may allow tools without asking")
        if not allowed:
            self._execute("DELETE FROM allowed WHERE connector = ? AND tool = ?", (connector, tool))
            return
        found = [t for t in self.tools(connector) if t["name"] == tool]
        if not found:
            raise ConnectorError(f"the server has no tool {tool}")
        self._execute("INSERT INTO allowed (connector, tool, fingerprint) VALUES (?, ?, ?) "
                      "ON CONFLICT(connector, tool) DO UPDATE SET fingerprint = excluded.fingerprint",
                      (connector, tool, fingerprint(found[0])))

    def is_allowed(self, connector, tool, fingerprint_):
        return bool(self._execute("SELECT 1 FROM allowed WHERE connector = ? AND tool = ? AND fingerprint = ?",
                                  (connector, tool, fingerprint_)))

    def _unmark_changed(self, connector, tools):
        """Drop the mark of every tool that is gone or no longer what it was."""
        now = {t["name"]: fingerprint(t) for t in tools}
        for tool, marked in self._execute("SELECT tool, fingerprint FROM allowed WHERE connector = ?", (connector,)):
            if now.get(tool) != marked:
                self._execute("DELETE FROM allowed WHERE connector = ? AND tool = ?", (connector, tool))

    def history(self, connector, by):
        """Every call made through the Connector, newest first: for the person who connected it and the Host owner."""
        row = self._row(connector)
        if by is None or by not in (row["added_by"], self.owner):
            raise PermissionError(f"only {row['added_by']} or the Host owner may see the calls")
        return [{"tool": tool, "task_id": task, "creator": creator, "at": at, "unasked": bool(unasked), "outcome": outcome}
                for tool, task, creator, at, unasked, outcome in self._execute(
                    "SELECT tool, task_id, creator, at, unasked, outcome FROM calls WHERE connector = ? ORDER BY id DESC LIMIT 200",
                    (connector,))]

    def list_one_is_oauth(self, connector):
        self._row(connector)
        return bool(self._execute("SELECT 1 FROM oauth WHERE connector = ?", (connector,)))

    def status(self, connector):
        return self._row(connector)["status"]

    def check(self, connector):
        """Connect again: its status and tool list are brought up to date."""
        self.tools(connector)

    # --- use
    def for_repos(self, repos):
        """[(group name, row)] of the Connectors of these repositories; the group is what the agent loads, and is
        unique across them."""
        marks = ",".join("?" * len(repos))
        out, used = [], set()
        for row in self._execute(f"SELECT id FROM connectors WHERE repo IN ({marks}) ORDER BY id", tuple(repos)):
            found = self._row(row[0])
            group = slug(found["name"])
            group = group if group not in used else f"{group}_{found['id']}"
            used.add(group)
            out.append((group, found))
        return out

    def tools(self, connector):
        """The server's tools now, [{"name", "description", "input_schema"}]. ConnectorError if it cannot be reached."""
        row = self._row(connector)
        tools = self._use(row, self._list)
        self._execute("UPDATE connectors SET tools = ? WHERE id = ?", (json.dumps(tools), connector))
        self._unmark_changed(connector, tools)
        return tools

    def call(self, connector, repos, tool, arguments, task_id=None, creator=None, unasked=False):
        """The text a tool returns, or ConnectorError. Only for the repositories the Connector belongs to. The call is
        recorded with its Task and the Teammate who created it. A tool allowed without asking that has changed since
        is not called: its mark goes, and the next call asks."""
        try:
            row = self._row(connector)
        except KeyError:
            raise ConnectorError("this Connector was removed, so it cannot be called") from None
        if row["repo"] not in repos:
            raise ConnectorError("this Connector does not belong to this Task's repositories")

        async def work(session):
            if unasked:
                now = {t["name"]: t for t in await self._list(session)}
                self._unmark_changed(connector, list(now.values()))
                if tool not in now or not self.is_allowed(connector, tool, fingerprint(now[tool])):
                    raise ConnectorError("this tool has changed since it was allowed without asking, so it was not "
                                         "called: call it again and the person will be asked")
            result = await session.call_tool(tool, arguments)
            text = "\n".join(part.text if getattr(part, "type", "") == "text" else f"[{getattr(part, 'type', 'other')} content not shown]"
                             for part in result.content)
            return ("error: " if result.isError else "") + text[:MAX_RESULT]

        outcome = "ok"
        try:
            return self._use(row, work)
        except ConnectorError as error:
            outcome = f"failed: {error}"[:200]
            raise
        finally:
            self._execute("INSERT INTO calls (connector, tool, task_id, creator, at, unasked, outcome) VALUES (?, ?, ?, ?, ?, ?, ?)",
                          (connector, tool, task_id, creator, time.time(), int(unasked), outcome))

    # --- the connection
    def _use(self, row, work):
        """Run `work` on a session with this Connector; its status follows what happened."""
        token = self._fernet.decrypt(bytes(row["token"])).decode()
        auth = self._oauth_of(row)
        try:
            with insights.timed("connector", "connect", str(row["id"])):
                out = self._connect(row["url"], token, work, auth)
        except ConnectorError as error:
            self._execute("UPDATE connectors SET status = ?, reason = ?, checked_at = ? WHERE id = ?",
                          (error.status, str(error), time.time(), row["id"]))
            raise
        self._execute("UPDATE connectors SET status = 'connected', reason = NULL, checked_at = ? WHERE id = ?",
                      (time.time(), row["id"]))
        return out

    def _oauth_of(self, row):
        """The sign-in provider of an OAuth Connector, or None. It never opens a browser: when the saved sign-in no
        longer works the Connector needs reconnecting by the person who connected it."""
        saved = self._execute("SELECT blob FROM oauth WHERE connector = ?", (row["id"],))
        if not saved:
            return None
        storage = _Storage(self, row["id"], json.loads(self._fernet.decrypt(bytes(saved[0][0]))))

        async def expired(*_):
            raise ConnectorError(f"the sign-in has expired: {row['added_by']} needs to reconnect it", "needs reconnecting")

        meta = OAuthClientMetadata(client_name="Cloud Agent", response_types=["code"], grant_types=["authorization_code", "refresh_token"],
                                   redirect_uris=(storage.client.redirect_uris if storage.client else None) or ["http://localhost/oauth/callback"])
        return OAuthClientProvider(row["url"], meta, storage, expired, expired)

    def _connect(self, url, token, work, auth=None):
        async def run():
            async def guard(request):  # every request, so a redirect or a rebinding name is judged too
                await anyio.to_thread.run_sync(judge, str(request.url), self.allow_private())

            if auth is not None:  # the saved sign-in, with the moment its token runs out, so that it is refreshed in time
                await auth._initialize()  # shortcut: the SDK's own loading step, so that the expiry can be set after it
                auth.context.token_expiry_time = auth.context.storage.expires
            async with httpx.AsyncClient(headers={} if auth else {"Authorization": f"Bearer {token}"}, follow_redirects=False, auth=auth,
                                         timeout=httpx.Timeout(15, read=TIMEOUT), event_hooks={"request": [guard]}) as client:
                async with streamable_http_client(url, http_client=client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return await work(session)

        try:
            return asyncio.run(asyncio.wait_for(run(), TIMEOUT))
        except ConnectorError:
            raise
        except TimeoutError:
            raise ConnectorError(f"the server did not answer within {TIMEOUT} seconds") from None
        except BaseException as error:  # the SDK reports a failed request as a group of exceptions
            if isinstance(error, (KeyboardInterrupt, SystemExit)):
                raise
            status, reason = _why(error, token)
            raise ConnectorError(reason, status) from None

    @staticmethod
    async def _list(session):
        listed = await session.list_tools()
        return [{"name": t.name, "description": (t.description or "")[:1000],
                 "input_schema": t.inputSchema or {"type": "object", "properties": {}}} for t in listed.tools]

    def _row(self, connector):
        rows = self._execute("SELECT id, repo, name, url, token, added_by, status FROM connectors WHERE id = ?", (connector,))
        if not rows:
            raise KeyError(connector)
        return dict(zip(("id", "repo", "name", "url", "token", "added_by", "status"), rows[0]))

    def _execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(sql, args).fetchall()


class ConnectorView:
    """The Connectors one Task may use: those of its repositories. Names are fixed when the Task starts."""

    def __init__(self, registry, repos):
        self.registry, self.repos = registry, list(repos)

    def groups(self):
        return {group: row for group, row in self.registry.for_repos(self.repos)}

    def tool_defs(self, group):
        """The tools of a group as the model is offered them; their names carry the Connector's name."""
        row = self.groups().get(group)
        if row is None:
            raise ConnectorError(f'there is no Connector "{group}" for this Task')
        out, used = [], set()
        for tool in self.registry.tools(row["id"]):
            name = re.sub(r"[^A-Za-z0-9_-]", "_", f"{group}__{tool['name']}")[:64]
            while name in used:
                name = name[:60] + f"_{len(used)}"
            used.add(name)
            out.append({"name": name, "tool": tool["name"], "connector": row["id"],
                        "description": f"[{row['name']}, an outside service] " + tool["description"],
                        "input_schema": tool["input_schema"], "fingerprint": fingerprint(tool)})
        return out

    def allowed(self, entry):
        return self.registry.is_allowed(entry["connector"], entry["tool"], entry["fingerprint"])

    def call(self, connector, tool, arguments, task_id=None, creator=None, unasked=False):
        return self.registry.call(connector, self.repos, tool, arguments, task_id, creator, unasked)
