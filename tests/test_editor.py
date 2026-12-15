"""The editor served through the Host, and how long a Sandbox stays usable after its Task."""
import socket
import threading
import time
import unittest

from cloud_agent import service as service_module
from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class EditorTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask, introduce = test_web.WebTest.ask, test_web.WebTest.introduce

    def start(self, *replies):
        self.clock = Clock()
        self.service = TaskService(self.tmp / "events.db", base.ScriptedProvider((base.NO_TESTS, *replies)),
                                   LocalSandbox, self.github, clock=self.clock, keep=True)
        self.server = make_server(self.service, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.introduce()
        self.task_id = self.service.submit(str(self.repo), "Greet", wait=False, creator="alice@example.test")
        while self.service.task(self.task_id)["status"] in ("queued", "running"):
            time.sleep(0.05)

    def test_the_creator_reaches_the_editor_of_a_finished_task_and_nobody_else(self):
        self.start(base.call("write_file", path="a.txt", content="x"), base.say("done"))
        status, page, _ = self.ask("GET", f"/editor/{self.task_id}/some/path?x=1")
        self.assertEqual(status, 200)
        # the browser's own address is not what the editor is told it is: it sees its own
        self.assertIn("editor /some/path?x=1", page)
        self.assertRegex(page, r"host=127\.0\.0\.1:\d+")
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/", user="bob@example.test")[0], 403)
        self.assertEqual(self.ask("GET", "/editor/nope/")[0], 404)
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/proxy/3000/")[0], 404)  # no way to Sandbox servers
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/", user=None)[0], 401)
        for odd in ("Proxy/3000/", "%2fproxy/3000/", "x/../absproxy/1/"):
            self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/{odd}")[0], 404, odd)
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}//x")[0], 400)
        # a page of another site cannot use the editor as the creator, plainly or as a websocket
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/", Origin="https://evil.example")[0], 403)
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/", **{"Sec-Fetch-Site": "cross-site"})[0], 403)

    def test_the_editors_address_is_unusable_without_the_secret(self):
        self.start(base.say("done"))
        port, headers = self.service.editor(self.task_id, "alice@example.test")
        direct = socket.create_connection(("127.0.0.1", port))
        direct.sendall(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        self.assertIn(b" 403 ", direct.recv(100))
        direct.close()
        self.assertTrue(headers)  # what the Host adds is known only to it

    def test_a_websocket_is_tunnelled(self):
        self.start(base.say("done"))
        connection = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10)
        connection.sendall(f"GET /editor/{self.task_id}/ws HTTP/1.1\r\nHost: x\r\nCookie: session={self.server.sessions.start('alice@example.test')}"
                           "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n".encode())
        seen = b""
        while b"\r\n\r\n" not in seen:
            seen += connection.recv(4096)
        self.assertIn(b" 101 ", seen)
        connection.sendall(b"ping")
        self.assertEqual(connection.recv(4), b"ping")
        connection.close()

    def test_a_sandbox_stays_until_idle_for_thirty_minutes_but_never_past_ninety(self):
        self.start(base.say("done"))
        for minutes in (20, 20, 29):  # each visit starts the idle time again
            self.clock.now += minutes * 60
            self.service.sweep()
            self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/")[0], 200)
        self.clock.now += 31 * 60  # idle too long
        self.service.sweep()
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/")[0], 404)

    def test_the_ninety_minute_limit_holds_for_a_sandbox_that_is_in_use(self):
        self.start(base.say("done"))
        for _ in range(4):
            self.clock.now += 25 * 60
            self.service.sweep()
            self.ask("GET", f"/editor/{self.task_id}/")
        self.assertEqual(self.ask("GET", f"/editor/{self.task_id}/")[0], 404)  # 100 minutes in


if __name__ == "__main__":
    unittest.main()
