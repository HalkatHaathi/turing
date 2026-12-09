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
            http = self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo: True)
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
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/remove", {}, BOB)[0], 403)
            self.assertEqual(self.ask("POST", "/api/connectors/99/remove", {}, ALICE)[0], 404)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/check", {}, BOB)[0], 200)
            self.assertEqual(self.ask("POST", f"/api/connectors/{row['id']}/remove", {}, BOSS)[0], 200)
            self.assertEqual(self.ask("GET", f"/api/connectors?repo={REPO}", user=ALICE)[1]["connectors"], [])


if __name__ == "__main__":
    unittest.main()
