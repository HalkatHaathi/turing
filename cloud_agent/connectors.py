"""Connectors: a repository's links to remote MCP servers (streamable HTTP), called from the Host with a bearer
token that one person gave. The whole team's Tasks on the repository act with that login, so every call waits for
the Task creator's approval (see loop.py), and the person is warned when connecting.

The token is encrypted with the master key beside the database, as Provider keys are, and is never listed, logged,
sent to a model or put in a Sandbox: calls are made here, on the Host. We run no server code.
"""
import asyncio
import ipaddress
import json
import logging
import re
import socket
import sqlite3
import time
import urllib.parse
from contextlib import closing

import anyio
import httpx
from cryptography.fernet import Fernet
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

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
            return "unreachable", str(leaf)
        if isinstance(leaf, httpx.HTTPStatusError):
            code = leaf.response.status_code
            if code in (401, 403):
                return "needs reconnecting", f"the server refused the token ({code})"
            if 300 <= code < 400:
                return "unreachable", "the server redirected, and redirects are not followed"
            return "unreachable", f"the server answered {code}"
    leaf = leaves[0]
    reason = f"{type(leaf).__name__}: {leaf}" if str(leaf) else type(leaf).__name__
    return "unreachable", reason.replace(token, "[token]")[:300]


class Registry:
    def __init__(self, path, owner=None):
        self.path, self.owner = f"{path}.connectors", owner
        self._fernet = Fernet(_master(path))
        self._execute("CREATE TABLE IF NOT EXISTS connectors (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, "
                      "name TEXT NOT NULL, url TEXT NOT NULL, token BLOB NOT NULL, added_by TEXT NOT NULL, "
                      "added_at REAL NOT NULL, status TEXT NOT NULL, reason TEXT, checked_at REAL, tools TEXT NOT NULL)")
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
        name = (name or "").strip()
        if not _NAME.fullmatch(name) or slug(name) in RESERVED:
            raise ConnectorError("name it with up to 40 letters, digits, spaces, dots or dashes")
        if self._execute("SELECT 1 FROM connectors WHERE repo = ? AND lower(name) = lower(?)", (repo, name)):
            raise ConnectorError(f"{repo} already has a Connector called {name}")
        token = (token or "").strip()
        if not token or len(token) > 4_000 or not token.isprintable():
            raise ConnectorError("give the token")
        judge(url, self.allow_private())
        tools = self._connect(url, token, self._list)
        self._execute("INSERT INTO connectors (repo, name, url, token, added_by, added_at, status, checked_at, tools) "
                      "VALUES (?, ?, ?, ?, ?, ?, 'connected', ?, ?)",
                      (repo, name, url, self._fernet.encrypt(token.encode()), by, time.time(), time.time(), json.dumps(tools)))
        return self._execute("SELECT max(id) FROM connectors")[0][0]

    def list(self, repo, person=None):
        """The Connectors of a repository as people see them: never the token, nor an address's query."""
        rows = self._execute("SELECT id, name, url, added_by, status, reason, checked_at, tools FROM connectors "
                             "WHERE repo = ? ORDER BY id", (repo,))
        return [{"id": i, "name": n, "url": shown(u), "added_by": by, "status": s, "reason": r, "checked_at": at,
                 "tools": [t["name"] for t in json.loads(tools)],
                 "can_remove": person is not None and person in (by, self.owner)}
                for i, n, u, by, s, r, at, tools in rows]

    def remove(self, connector, by):
        """The person who connected, or the Host owner. It is gone from the next call, in running Tasks too."""
        row = self._row(connector)
        if by is None or by not in (row["added_by"], self.owner):
            raise PermissionError(f"only {row['added_by']} or the Host owner may remove this Connector")
        self._execute("DELETE FROM connectors WHERE id = ?", (connector,))
        return row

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
        return tools

    def call(self, connector, repos, tool, arguments):
        """The text a tool returns, or ConnectorError. Only for the repositories the Connector belongs to."""
        try:
            row = self._row(connector)
        except KeyError:
            raise ConnectorError("this Connector was removed, so it cannot be called") from None
        if row["repo"] not in repos:
            raise ConnectorError("this Connector does not belong to this Task's repositories")

        async def work(session):
            result = await session.call_tool(tool, arguments)
            text = "\n".join(part.text if getattr(part, "type", "") == "text" else f"[{getattr(part, 'type', 'other')} content not shown]"
                             for part in result.content)
            return ("error: " if result.isError else "") + text[:MAX_RESULT]

        return self._use(row, work)

    # --- the connection
    def _use(self, row, work):
        """Run `work` on a session with this Connector; its status follows what happened."""
        token = self._fernet.decrypt(bytes(row["token"])).decode()
        try:
            out = self._connect(row["url"], token, work)
        except ConnectorError as error:
            self._execute("UPDATE connectors SET status = ?, reason = ?, checked_at = ? WHERE id = ?",
                          (error.status, str(error), time.time(), row["id"]))
            raise
        self._execute("UPDATE connectors SET status = 'connected', reason = NULL, checked_at = ? WHERE id = ?",
                      (time.time(), row["id"]))
        return out

    def _connect(self, url, token, work):
        async def run():
            async def guard(request):  # every request, so a redirect or a rebinding name is judged too
                await anyio.to_thread.run_sync(judge, str(request.url), self.allow_private())

            async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, follow_redirects=False,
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
                        "input_schema": tool["input_schema"]})
        return out

    def call(self, connector, tool, arguments):
        return self.registry.call(connector, self.repos, tool, arguments)
