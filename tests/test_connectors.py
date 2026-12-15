"""The Connector registry against a fake MCP server: tokens, the address guard, status, removal."""
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from cloud_agent.connectors import ConnectorError, ConnectorView, Registry, judge

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .fake_mcp import FakeMCP

ALICE, BOB, BOSS = "alice@example.test", "bob@example.test", "boss@example.test"
REPO = "me/app"


class RegistryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.server = FakeMCP().__enter__()
        self.addCleanup(self.server.__exit__)
        self.registry = Registry(self.tmp / "web.db", owner=BOSS)
        self.registry.set_allow_private(True, BOSS)  # the fake server is on this computer

    def connect(self, name="Tracker", token="secret-token", by=ALICE):
        return self.registry.add(REPO, name, self.server.url, token, by)

    def test_connecting_lists_the_tools_and_the_list_never_shows_the_token(self):
        number = self.connect()
        [row] = self.registry.list(REPO, ALICE)
        self.assertEqual((row["name"], row["status"], row["added_by"], row["tools"]),
                         ("Tracker", "connected", ALICE, ["search_issues", "close_issue", "fail"]))
        self.assertNotIn("secret-token", repr(self.registry.list(REPO, BOB)))
        self.assertNotIn(b"secret-token", sqlite3.connect(f"{self.tmp / 'web.db'}.connectors").execute(
            "SELECT token FROM connectors").fetchone()[0])  # encrypted at rest
        self.assertEqual(self.server.requests[0][2], "Bearer secret-token")  # but sent to the server
        self.assertEqual(number, 1)

    def test_a_wrong_token_is_refused_and_nothing_is_kept(self):
        with self.assertRaisesRegex(ConnectorError, "refused the token"):
            self.connect(token="wrong-token")
        self.assertEqual(self.registry.list(REPO), [])

    def test_a_tool_call_returns_its_text_and_an_error_says_so(self):
        number = self.connect()
        out = self.registry.call(number, [REPO], "search_issues", {"query": "login"})
        self.assertIn("2 issues match login", out)
        self.assertTrue(self.registry.call(number, [REPO], "fail", {"reason": "boom"}).startswith("error: "))

    def test_a_connector_serves_only_its_repository_and_only_while_it_exists(self):
        number = self.connect()
        with self.assertRaisesRegex(ConnectorError, "does not belong"):
            self.registry.call(number, ["other/repo"], "close_issue", {"id": "1"})
        with self.assertRaises(PermissionError):
            self.registry.remove(number, BOB)
        self.registry.remove(number, BOSS)
        self.assertEqual(self.registry.list(REPO), [])
        with self.assertRaisesRegex(ConnectorError, "was removed"):
            self.registry.call(number, [REPO], "close_issue", {"id": "1"})
        self.assertEqual([c for c in self.server.calls if c[0] == "close_issue"], [])

    def test_the_person_who_connected_removes_it(self):
        self.registry.remove(self.connect(), ALICE)
        self.assertEqual(self.registry.list(REPO), [])

    def test_status_follows_the_server(self):
        number = self.connect()
        self.server.token = "rotated"
        with self.assertRaisesRegex(ConnectorError, "refused the token"):
            self.registry.call(number, [REPO], "close_issue", {"id": "1"})
        self.assertEqual(self.registry.list(REPO)[0]["status"], "needs reconnecting")
        self.server.token = "secret-token"
        self.registry.check(number)
        self.assertEqual(self.registry.list(REPO)[0]["status"], "connected")
        self.server.server.should_exit = True
        self.server.thread.join(5)
        with self.assertRaises(ConnectorError):
            self.registry.check(number)
        row = self.registry.list(REPO)[0]
        self.assertEqual(row["status"], "unreachable")
        self.assertNotIn("secret-token", row["reason"])

    def test_redirects_are_not_followed(self):
        self.server.redirect = True
        with self.assertRaisesRegex(ConnectorError, "redirect"):
            self.connect()
        self.assertEqual([r for r in self.server.requests if r[1] != "/mcp"], [])

    def test_names_must_be_new_and_ordinary_and_the_token_given(self):
        self.connect()
        for name, token in (("Tracker", "x"), ("tracker", "x"), ("", "x"), ("browser", "x"), ("a" * 50, "x"), ("Other", "")):
            with self.assertRaises(ConnectorError):
                self.registry.add(REPO, name, self.server.url, token, ALICE)

    def test_the_group_names_are_unique_across_repositories_and_tool_names_carry_the_connectors_name(self):
        self.connect()
        self.registry.add("me/lib", "Tracker", self.server.url, "secret-token", ALICE)
        view = ConnectorView(self.registry, [REPO, "me/lib"])
        self.assertEqual(list(view.groups()), ["tracker", "tracker_2"])
        names = [t["name"] for t in view.tool_defs("tracker")]
        self.assertEqual(names, ["tracker__search_issues", "tracker__close_issue", "tracker__fail"])
        self.assertTrue(view.tool_defs("tracker")[0]["description"].startswith("[Tracker, an outside service]"))
        with self.assertRaises(ConnectorError):
            view.tool_defs("nothing")


class AllowanceTest(unittest.TestCase):
    setUp, connect = RegistryTest.setUp, RegistryTest.connect

    def test_only_the_person_who_connected_marks_a_tool_and_a_change_removes_the_mark(self):
        number = self.connect()
        for who in (BOB, BOSS):
            with self.assertRaises(PermissionError):
                self.registry.allow(number, "search_issues", True, who)
        with self.assertRaises(ConnectorError):
            self.registry.allow(number, "nothing", True, ALICE)
        self.registry.allow(number, "search_issues", True, ALICE)
        self.assertEqual(self.registry.list(REPO)[0]["allowed"], ["search_issues"])
        [tool] = [t for t in self.registry.tools(number) if t["name"] == "search_issues"]
        from cloud_agent.connectors import fingerprint
        self.assertTrue(self.registry.is_allowed(number, "search_issues", fingerprint(tool)))
        self.assertFalse(self.registry.is_allowed(number, "close_issue", fingerprint(tool)))
        self.server.change_tool()
        # an unasked call to the changed tool is refused and the mark goes
        with self.assertRaisesRegex(ConnectorError, "has changed"):
            self.registry.call(number, [REPO], "search_issues", {"query": "x"}, "t1", ALICE, unasked=True)
        self.assertEqual(self.server.calls, [])
        self.assertEqual(self.registry.list(REPO)[0]["allowed"], [])
        self.registry.allow(number, "search_issues", True, ALICE)  # allowed again, as it now is
        self.registry.allow(number, "search_issues", False, ALICE)
        self.assertEqual(self.registry.list(REPO)[0]["allowed"], [])

    def test_a_refresh_of_the_tool_list_drops_the_mark_of_a_changed_tool(self):
        number = self.connect()
        self.registry.allow(number, "close_issue", True, ALICE)
        self.server.change_tool("close_issue")
        self.registry.tools(number)
        self.assertEqual(self.registry.list(REPO)[0]["allowed"], [])

    def test_calls_are_listed_with_their_task_and_creator_for_whoever_connected_and_the_owner(self):
        number = self.connect()
        self.registry.call(number, [REPO], "close_issue", {"id": "1"}, "task-1", BOB)
        self.registry.call(number, [REPO], "search_issues", {"query": "q"}, "task-2", ALICE)
        [second, first] = self.registry.history(number, ALICE)
        self.assertEqual(second["task_id"], "task-2")
        self.assertEqual((first["tool"], first["task_id"], first["creator"], first["unasked"]), ("close_issue", "task-1", BOB, False))
        self.assertEqual(len(self.registry.history(number, BOSS)), 2)
        with self.assertRaises(PermissionError):
            self.registry.history(number, BOB)


REDIRECT = "http://127.0.0.1:9/oauth/callback"


def approve(authorize_url):
    """What the person's browser does: sign in at the server, which sends it back with a code. Returns (code, state)."""
    import httpx
    import urllib.parse
    back = httpx.get(authorize_url, follow_redirects=False)
    assert back.status_code == 302, back.text
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(back.headers["location"]).query)
    return query["code"][0], query["state"][0]


class OAuthTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.server = FakeMCP(oauth=True).__enter__()
        self.addCleanup(self.server.__exit__)
        self.registry = Registry(self.tmp / "web.db", owner=BOSS)
        self.registry.set_allow_private(True, BOSS)

    def sign_in(self, by=ALICE, name="Tracker", **options):
        url = self.registry.begin_oauth(REPO, name, self.server.url, by, REDIRECT, **options)
        code, state = approve(url)
        return self.registry.finish_oauth(state, code, by)

    def test_signing_in_registers_a_client_uses_pkce_and_keeps_tokens_out_of_the_list(self):
        number = self.sign_in()
        [row] = self.registry.list(REPO, ALICE)
        self.assertEqual((row["status"], row["oauth"], row["tools"][0], row["can_allow"]), ("connected", True, "search_issues", True))
        [(client, params)] = self.server.authorizer.authorizations
        self.assertTrue(params.code_challenge)  # PKCE
        self.assertEqual(len(self.server.authorizer.clients), 1)  # registered by itself
        [token] = list(self.server.authorizer.access)
        self.assertNotIn(token, repr(self.registry.list(REPO, BOB)))
        self.assertNotIn(token.encode(), sqlite3.connect(f"{self.tmp / 'web.db'}.connectors").execute("SELECT blob FROM oauth").fetchone()[0])
        self.assertIn("2 issues", self.registry.call(number, [REPO], "search_issues", {"query": "x"}))
        self.assertEqual(self.server.requests[-1][2], f"Bearer {token}")

    def test_only_the_person_who_started_a_sign_in_can_finish_it(self):
        url = self.registry.begin_oauth(REPO, "Tracker", self.server.url, ALICE, REDIRECT)
        code, state = approve(url)
        with self.assertRaises(PermissionError):
            self.registry.finish_oauth(state, code, BOB)
        with self.assertRaises(PermissionError):
            self.registry.finish_oauth(state, code, None)
        with self.assertRaisesRegex(ConnectorError, "unknown or has run out"):
            self.registry.finish_oauth("nonsense", code, ALICE)
        self.assertEqual(self.registry.list(REPO), [])
        self.assertTrue(self.registry.finish_oauth(state, code, ALICE))

    def test_a_sign_in_the_person_walked_away_from_is_cancelled(self):
        url = self.registry.begin_oauth(REPO, "Tracker", self.server.url, ALICE, REDIRECT)
        state = approve(url)[1]
        with self.assertRaisesRegex(ConnectorError, "not completed"):
            self.registry.finish_oauth(state, None, ALICE, error="access_denied")
        self.assertEqual(self.registry.list(REPO), [])

    def test_a_manual_client_is_used_when_the_server_will_not_register_one(self):
        from mcp.shared.auth import OAuthClientInformationFull
        self.server.authorizer.clients["manual-id"] = OAuthClientInformationFull(
            client_id="manual-id", redirect_uris=[REDIRECT], token_endpoint_auth_method="none",
            grant_types=["authorization_code", "refresh_token"], response_types=["code"])
        self.sign_in(client_id="manual-id")
        self.assertEqual(list(self.server.authorizer.clients), ["manual-id"])
        self.assertEqual(self.server.authorizer.authorizations[0][0], "manual-id")

    def test_an_expired_token_is_refreshed_without_asking_anyone(self):
        number = self.sign_in()
        self.server.authorizer.lifetime = 3600
        first = list(self.server.authorizer.access)
        # make the saved token look old
        from cloud_agent.connectors import _Storage
        row = self.registry._row(number)
        storage = _Storage(self.registry, number, __import__("json").loads(self.registry._fernet.decrypt(bytes(self.registry._execute(
            "SELECT blob FROM oauth WHERE connector = ?", (number,))[0][0]))))
        storage.expires = 1
        storage.save()
        self.assertIn("2 issues", self.registry.call(number, [REPO], "search_issues", {"query": "x"}))
        self.assertEqual(len(self.server.authorizer.access), 2)  # a new access token came from the refresh token
        self.assertNotIn(first[0], [r[2] for r in self.server.requests[-3:]])
        self.assertEqual(self.registry.list(REPO)[0]["status"], "connected")

    def test_a_refused_refresh_needs_reconnecting_and_only_the_person_who_connected_can_do_it(self):
        number = self.sign_in()
        self.server.authorizer.refused = True
        self.server.authorizer.access.clear()  # the server forgot the access token too
        with self.assertRaisesRegex(ConnectorError, "needs to reconnect"):
            self.registry.call(number, [REPO], "search_issues", {"query": "x"})
        [row] = self.registry.list(REPO, BOB)
        self.assertEqual(row["status"], "needs reconnecting")
        self.assertIn(ALICE, row["reason"])  # others see whom to ask
        self.assertEqual(self.server.calls, [])
        with self.assertRaises(PermissionError):
            self.registry.begin_oauth(None, None, None, BOB, REDIRECT, connector=number)
        self.server.authorizer.refused = False
        code, state = approve(self.registry.begin_oauth(None, None, None, ALICE, REDIRECT, connector=number))
        self.assertEqual(self.registry.finish_oauth(state, code, ALICE), number)
        self.assertEqual(self.registry.list(REPO)[0]["status"], "connected")
        self.assertIn("2 issues", self.registry.call(number, [REPO], "search_issues", {"query": "x"}))

    def test_a_token_connector_is_reconnected_with_a_new_token_by_its_owner_only(self):
        with FakeMCP() as plain:
            number = self.registry.add(REPO, "Plain", plain.url, "secret-token", ALICE)
            plain.token = "rotated"
            with self.assertRaises(ConnectorError):
                self.registry.check(number)
            self.assertEqual(self.registry.list(REPO)[0]["status"], "needs reconnecting")
            with self.assertRaises(PermissionError):
                self.registry.reconnect_token(number, "rotated", BOB)
            with self.assertRaises(ConnectorError):
                self.registry.reconnect_token(number, "wrong", ALICE)
            self.registry.reconnect_token(number, "rotated", ALICE)
            self.assertEqual(self.registry.list(REPO)[0]["status"], "connected")
            self.assertIn("2 issues", self.registry.call(number, [REPO], "search_issues", {"query": "x"}))


class AddressGuardTest(unittest.TestCase):
    def test_private_and_tailscale_and_odd_addresses_are_refused_unless_allowed(self):
        for url in ("https://127.0.0.1/mcp", "https://localhost/mcp", "https://10.0.0.5/mcp", "https://192.168.1.2/mcp",
                    "https://169.254.169.254/latest", "https://100.64.1.2/mcp", "https://[::1]/mcp",
                    "https://[fd7a:115c:a1e0::1]/mcp", "https://[::ffff:10.0.0.1]/mcp", "http://8.8.8.8/mcp",
                    "https://user:pw@8.8.8.8/mcp", "ftp://8.8.8.8/mcp", "https:///mcp", "not a url"):
            with self.assertRaises(ConnectorError, msg=url):
                judge(url, False)
        self.assertEqual(judge("https://8.8.8.8/mcp", False), "https://8.8.8.8/mcp")
        self.assertEqual(judge("http://127.0.0.1:8000/mcp", True), "http://127.0.0.1:8000/mcp")  # allowed by the owner
        with self.assertRaisesRegex(ConnectorError, "https"):
            judge("http://8.8.8.8/mcp", True)  # a public address is https only

    def test_a_name_is_resolved_before_it_is_judged(self):
        import socket
        from unittest import mock
        answer = lambda address: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        with mock.patch("socket.getaddrinfo", return_value=answer("10.1.2.3")):
            with self.assertRaisesRegex(ConnectorError, "private"):
                judge("https://tools.example.test/mcp", False)
        with mock.patch("socket.getaddrinfo", return_value=answer("8.8.4.4") + answer("192.168.0.9")):
            with self.assertRaises(ConnectorError):  # one private answer among public ones is enough
                judge("https://tools.example.test/mcp", False)
        with mock.patch("socket.getaddrinfo", return_value=answer("8.8.4.4")):
            judge("https://tools.example.test/mcp", False)
        with mock.patch("socket.getaddrinfo", side_effect=OSError):
            with self.assertRaisesRegex(ConnectorError, "cannot be found"):
                judge("https://nowhere.example.test/mcp", False)

    def test_only_the_host_owner_allows_private_addresses(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        registry = Registry(Path(tmp.name) / "web.db", owner=BOSS)
        with self.assertRaises(PermissionError):
            registry.set_allow_private(True, ALICE)
        self.assertFalse(registry.allow_private())
        registry.set_allow_private(True, BOSS)
        self.assertTrue(registry.allow_private())
        with self.assertRaisesRegex(ConnectorError, "not allowed"):
            registry.set_allow_private(False, BOSS) or registry.add(REPO, "X", "https://127.0.0.1/mcp", "t", ALICE)


class ConnectorsWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def test_routes_check_who_is_asking_and_never_show_the_token(self):
        with FakeMCP() as server:
            registry = Registry(self.tmp / "events.db", owner=BOSS)
            service = TaskService(self.tmp / "events.db", ScriptedProvider([]), LocalSandbox, self.github, connectors=registry)
            http = self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: True)
            threading.Thread(target=http.serve_forever, daemon=True).start()
            self.addCleanup(http.server_close)
            self.addCleanup(http.shutdown)
            body = {"repo": REPO, "name": "Tracker", "url": server.url, "token": "secret-token", "acknowledged": True}
            self.assertEqual(self.ask("POST", "/api/connectors", body, user=None)[0], 401)
            self.assertEqual(self.ask("POST", "/api/connectors", {**body, "acknowledged": False}, ALICE)[0], 400)
            # the fake server is on this computer: refused until the Host owner allows it
            code, answer, _ = self.ask("POST", "/api/connectors", body, ALICE)
            self.assertEqual(code, 400)
            self.assertIn("not allowed", answer["error"])
            self.assertEqual(self.ask("POST", "/api/connectors/private", {"allow": True}, ALICE)[0], 403)
            self.assertEqual(self.ask("POST", "/api/connectors/private", {"allow": True}, BOSS)[0], 200)
            self.assertEqual(self.ask("POST", "/api/connectors", {**body, "token": "wrong"}, ALICE)[0], 400)
            self.assertEqual(self.ask("POST", "/api/connectors", body, ALICE)[0], 201)
            code, listed, _ = self.ask("GET", f"/api/connectors?repo={REPO}", user=BOB)
            self.assertNotIn("secret-token", str(listed))
            [row] = listed["connectors"]
            self.assertEqual((row["name"], row["added_by"], row["status"], row["can_remove"]), ("Tracker", ALICE, "connected", False))
            self.assertFalse(listed["owner"])
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/allow", {"tool": "close_issue", "allow": True}, BOB)[0], 403)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/allow", {"tool": "nothing", "allow": True}, ALICE)[0], 400)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/allow", {"tool": "close_issue", "allow": True}, ALICE)[0], 200)
            self.assertEqual(self.ask("GET", f"/api/connectors?repo={REPO}", user=BOB)[1]["connectors"][0]["allowed"], ["close_issue"])
            self.assertEqual(self.ask("GET", f"/api/connectors/{row['id']}/calls", user=BOB)[0], 403)
            self.assertEqual(self.ask("GET", f"/api/connectors/{row['id']}/calls", user=BOSS)[0], 200)
            self.assertEqual(self.ask("GET", "/api/connectors/99/calls", user=ALICE)[0], 404)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/remove", {}, BOB)[0], 403)
            self.assertEqual(self.ask("POST", "/api/connectors/99/remove", {}, ALICE)[0], 404)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/check", {}, BOB)[0], 200)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/remove", {}, BOSS)[0], 200)
            self.assertEqual(self.ask("GET", f"/api/connectors?repo={REPO}", user=ALICE)[1]["connectors"], [])


class OAuthWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def serve(self, public_url):
        self.registry = Registry(self.tmp / "events.db", owner=BOSS)
        self.registry.set_allow_private(True, BOSS)
        service = TaskService(self.tmp / "events.db", ScriptedProvider([]), LocalSandbox, self.github, connectors=self.registry)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: True, public_url=public_url)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_the_sign_in_runs_through_the_routes_and_comes_back_to_the_person_who_started_it(self):
        with FakeMCP(oauth=True) as remote:
            body = {"repo": REPO, "name": "Tracker", "url": remote.url, "oauth": True, "acknowledged": True}
            self.serve(None)
            code, answer, _ = self.ask("POST", "/api/connectors", body, ALICE)
            self.assertEqual(code, 400)
            self.assertIn("public address", answer["error"])
            self.server.shutdown()
            self.serve("http://127.0.0.1:9")
            self.assertEqual(self.ask("POST", "/api/connectors", {**body, "acknowledged": False}, ALICE)[0], 400)
            code, answer, _ = self.ask("POST", "/api/connectors", body, ALICE)
            self.assertEqual(code, 200, answer)
            authorized, state = approve(answer["authorize"])
            self.assertEqual(self.ask("GET", f"/oauth/callback?code={authorized}&state={state}", user=None)[0], 401)
            self.assertEqual(self.ask("GET", f"/oauth/callback?code={authorized}&state={state}", user=BOB)[0], 403)
            self.assertEqual(self.ask("GET", f"/oauth/callback?code={authorized}&state=nope", user=ALICE)[0], 400)
            self.assertEqual(self.ask("GET", f"/oauth/callback?code={authorized}&state={state}", user=ALICE)[0], 200)
            [row] = self.ask("GET", f"/api/connectors?repo={REPO}", user=BOB)[1]["connectors"]
            self.assertEqual((row["status"], row["oauth"], row["added_by"]), ("connected", True, ALICE))
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/reconnect", {}, BOB)[0], 403)
            code, answer, _ = self.ask("POST", f"/api/connectors/{row['id']}/reconnect", {}, ALICE)
            self.assertEqual(code, 200, answer)
            self.assertIn("/authorize", answer["authorize"])


if __name__ == "__main__":
    unittest.main()
