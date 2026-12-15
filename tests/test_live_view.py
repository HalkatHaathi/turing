"""The Live view: the creator's files, shell, Sandbox and Hand edits, through the web server."""
import base64
import json
import os
import socket
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import KEEP_MAX, TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web

ALICE, BOB = "alice@example.test", "bob@example.test"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


class LiveViewTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask, introduce = test_web.WebTest.ask, test_web.WebTest.introduce

    def start(self):
        self.clock = Clock()
        self.service = TaskService(
            self.tmp / "events.db",
            ScriptedProvider([base.NO_TESTS, base.call("write_file", path="greeting.txt", content="hello world\n"),
                              base.say("done")]),
            LocalSandbox, self.github, clock=self.clock, keep=True)
        self.server = make_server(self.service, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.introduce(ALICE, BOB)
        self.id = self.service.submit(str(self.repo), "Greet", creator=ALICE)
        self.api = f"/api/tasks/{self.id}"

    def get(self, path, user=ALICE):
        return self.ask("GET", f"{self.api}/{path}", user=user)[:2]

    def post(self, path, body, user=ALICE):
        return self.ask("POST", f"{self.api}/{path}", body, user=user)[:2]

    def test_the_creator_reads_and_saves_files_and_nobody_else_does(self):
        self.start()
        status, listed = self.get("files")
        self.assertEqual((status, [e["name"] for e in listed["entries"]]), (200, ["greeting.txt"]))
        _, opened = self.get("file?path=greeting.txt")
        self.assertEqual(opened["content"], "hello world\n")
        self.assertEqual(self.get("files", BOB)[0], 403)
        self.assertEqual(self.get("file?path=greeting.txt", BOB)[0], 403)
        change = {"path": "greeting.txt", "content": "hi\n", "version": opened["version"]}
        self.assertEqual(self.post("file", change, BOB)[0], 403)
        self.assertEqual(self.post("file", change)[0], 200)
        status, answer = self.post("file", {**change, "content": "lost\n"})  # the version is old now
        self.assertEqual(status, 409)
        self.assertIn("changed since", answer["error"])
        self.assertEqual(self.get("file?path=greeting.txt")[1]["content"], "hi\n")

    def test_paths_cannot_leave_the_tasks_files(self):
        self.start()
        for path in ("../x", "/etc/hosts", ".git/config", "a/../../x"):
            self.assertEqual(self.get(f"file?path={path}")[0], 409, path)
        box = self.service._boxes[self.id]["sandbox"]
        os.symlink("/etc", box.root / "out")
        self.assertEqual(self.get("files?path=out")[0], 409)
        (box.root / "blob").write_bytes(b"\0\1")
        self.assertTrue(self.get("file?path=blob")[1]["binary"])

    def test_hand_edits_are_pushed_only_on_request_and_as_seen(self):
        self.start()
        self.assertEqual(self.get("edits")[1]["repos"], [])
        _, opened = self.get("file?path=greeting.txt")
        self.post("file", {"path": "greeting.txt", "content": "by hand\n", "version": opened["version"]})
        _, edits = self.get("edits")
        self.assertIn("+by hand", edits["repos"][0]["patch"])
        self.assertEqual(self.github.pushes, [])
        self.assertEqual(self.post("push-edits", {"version": "something else"})[0], 409)
        self.assertEqual(self.post("push-edits", {"version": edits["version"]}, BOB)[0], 403)
        status, answer = self.post("push-edits", {"version": edits["version"]})
        self.assertEqual(status, 200, answer)
        [push] = self.github.pushes
        self.assertIn("+by hand", push["patch"])
        self.assertIn("Not tested", push["message"])
        self.assertEqual(self.get("edits")[1]["repos"], [])
        self.assertIn("+by hand", self.service.changes(self.id))

    def test_a_removed_sandbox_can_be_started_again_with_the_tasks_code(self):
        self.start()
        self.clock.now += KEEP_MAX + 1
        self.service.sweep()
        self.assertEqual(self.get("files")[0], 404)
        self.assertEqual(self.post("sandbox", {}, BOB)[0], 403)
        self.assertEqual(self.post("sandbox", {})[1], {"notes": []})
        self.assertEqual(self.get("file?path=greeting.txt")[1]["content"], "hello world\n")
        self.assertEqual(len(self.service._boxes), 1)

    def test_changes_pushed_from_a_started_sandbox_keep_the_agents_work_and_are_not_put_back_twice(self):
        self.start()
        self.clock.now += KEEP_MAX + 1
        self.service.sweep()
        self.post("sandbox", {})
        (self.service._boxes[self.id]["sandbox"].root / "new.txt").write_text("by hand\n")
        self.assertEqual(self.post("push-edits", {"version": self.get("edits")[1]["version"]})[0], 200)
        patch = self.service.changes(self.id)
        self.assertIn("+hello world", patch)
        self.assertIn("+by hand", patch)
        self.clock.now += KEEP_MAX + 1
        self.service.sweep()
        self.assertEqual(self.post("sandbox", {})[1], {"notes": []})
        self.assertEqual(self.get("file?path=new.txt")[1]["content"], "by hand\n")

    def test_no_follow_up_starts_while_changes_are_being_pushed(self):
        self.start()
        self.service._pushing.add(self.id)
        status, answer = self.post("follow-up", {"message": "more"})
        self.assertEqual(status, 409)
        self.assertIn("being pushed", answer["error"])

    def test_a_repositorys_own_modules_do_not_break_the_file_tree(self):
        self.start()
        (self.service._boxes[self.id]["sandbox"].root / "json.py").write_text("raise SystemExit(1)\n")
        self.assertEqual(self.get("files")[0], 200)

    def test_the_browser_can_be_opened_though_the_agent_never_used_it(self):
        self.start()
        self.assertTrue(self.ask("GET", self.api)[1]["watch"])
        self.assertEqual(self.get("address")[1], {"url": ""})
        self.assertEqual(self.ask("GET", f"/browser/{self.id}/")[0], 302)
        self.assertEqual(self.get("address")[1], {"url": "http://fake.test/"})

    def upgrade(self, user=ALICE, origin=None):
        connection = socket.create_connection(("127.0.0.1", self.server.server_port), timeout=10)
        self.addCleanup(connection.close)
        host = f"127.0.0.1:{self.server.server_port}"
        connection.sendall((f"GET /terminal/{self.id}/ws HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {base64.b64encode(b'k' * 16).decode()}\r\n"
                            f"Origin: {origin or 'http://' + host}\r\nCookie: session={self.server.sessions.start(user)}\r\n\r\n").encode())
        return connection

    def test_the_terminal_runs_commands_for_the_creator_from_this_site_only(self):
        self.start()
        self.assertIn(b" 403 ", self.upgrade(BOB).recv(200))
        self.assertIn(b" 403 ", self.upgrade(origin="https://evil.example").recv(200))
        self.assertEqual(self.ask("GET", f"/terminal/{self.id}/ws",
                                  Origin=f"http://127.0.0.1:{self.server.server_port}")[0], 400)
        shell = self.upgrade()
        for message in ({"resize": [100, 30]}, {"in": "cat greeting.txt; stty size\n"}):
            data = json.dumps(message).encode()
            shell.sendall(bytes([0x81, 0x80 | len(data)]) + b"\0\0\0\0" + data)  # an all-zero mask
        seen, deadline = b"", time.monotonic() + 15
        while not (b"hello world" in seen and b"30 100" in seen):
            self.assertLess(time.monotonic(), deadline, seen)
            seen += shell.recv(4096)
        self.assertIn(b" 101 ", seen)
        shell.sendall(bytes([0x88, 0x80]) + b"\0\0\0\0")


if __name__ == "__main__":
    unittest.main()
