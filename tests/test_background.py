"""Long commands go to the background: the agent carries on, and the person sees and stops them."""
import os
import threading
import time
import unittest

from cloud_agent import loop
from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from .test_steering import Gated
from .test_web import WebTest


class BackgroundTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask, introduce = WebTest.ask, WebTest.introduce

    def start(self, *replies, at=99):
        self.addCleanup(setattr, loop, "BACKGROUND_AFTER", loop.BACKGROUND_AFTER)
        loop.BACKGROUND_AFTER = 0.3
        self.provider = Gated([base.NO_TESTS, *replies], at)
        self.addCleanup(self.provider.release.set)
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github, keep=True)
        return self.service.submit(str(self.repo), "Greet", wait=False, creator="alice@example.test")

    def until(self, condition):
        deadline = time.monotonic() + 30
        while not condition():
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)

    def finished(self, task_id):
        self.until(lambda: self.service.task(task_id)["status"] not in ("queued", "running"))

    def results(self, task_id):
        return [e["output"] for e in self.service.events(task_id) if e["type"] == "tool_result"][1:]

    def gone(self, pidfile):
        def check():
            try:
                os.kill(int(pidfile.read_text()), 0)
            except ProcessLookupError:
                return True
            return False
        self.until(check)

    def test_the_agent_carries_on_and_can_wait_for_the_command(self):
        task_id = self.start(base.call("run_command", command="echo first; sleep 1; echo last"),
                             base.call("run_command", command="echo meanwhile"),
                             base.call("check_command", job="1", wait="20"), base.say("done"))
        self.finished(task_id)
        started, meanwhile, checked = self.results(task_id)
        self.assertIn("background as job 1", started)
        self.assertEqual(meanwhile, "exit code 0\nmeanwhile\n")
        self.assertIn("exit code 0\nfirst\nlast\n", checked)
        [job] = self.service.background(task_id)
        self.assertEqual((job["status"], job["exit_code"]), ("done", 0))

    def test_the_agent_is_told_when_a_command_ends_by_itself(self):
        task_id = self.start(base.call("run_command", command="sleep 0.6; echo built; exit 3"),
                             base.call("run_command", command="sleep 1.5"), base.say("done"), base.say("done"))
        self.finished(task_id)
        told = [m["text"] for m in self.provider.seen[-1] if m["role"] == "user"]
        self.assertTrue(any("job 1 ended: exit code 3" in t and "built" in t for t in told), told)

    def test_finishing_with_a_command_still_running_warns_once_and_then_stops_it(self):
        pid = self.tmp / "pid"
        task_id = self.start(base.call("run_command", command=f"echo $$ > {pid}; sleep 60"),
                             base.say("done"), base.say("done"))
        self.finished(task_id)
        self.assertEqual(self.service.task(task_id)["status"], "no_changes")
        self.assertIn("Still running in the background: job 1", self.provider.seen[-1][-1]["text"])
        self.assertEqual(self.service.background(task_id)[0]["status"], "stopped")
        self.gone(pid)

    def test_a_message_moves_the_command_to_the_background_at_once(self):
        task_id = self.start(base.call("run_command", command="sleep 60"), base.say("heard"), base.say("done"))
        loop.BACKGROUND_AFTER = 60
        self.until(lambda: any(e["type"] == "tool_started" and e["id"] == "run_command"
                               for e in self.service.events(task_id)))
        self.service.message(task_id, "what are you doing?")
        self.finished(task_id)
        self.assertIn("background as job 1", self.results(task_id)[0])

    def test_stopping_the_task_stops_a_command_it_is_waiting_for(self):
        pid = self.tmp / "pid"
        task_id = self.start(base.call("run_command", command=f"echo $$ > {pid}; sleep 60"))
        loop.BACKGROUND_AFTER = 60
        self.until(pid.exists)
        self.service.stop(task_id)
        self.finished(task_id)
        self.assertEqual(self.service.task(task_id)["status"], "stopped")
        self.gone(pid)

    def test_the_window_lists_output_and_only_the_creator_may_stop(self):
        pid = self.tmp / "pid"
        task_id = self.start(base.call("run_command", command=f"echo $$ > {pid}; echo serving; sleep 60"),
                             base.say("done"), base.say("done"), at=2)
        server = make_server(self.service, "127.0.0.1", 0)
        self.server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.introduce()
        path = f"/api/tasks/{task_id}/jobs"
        self.assertTrue(self.provider.entered.wait(30))

        status, [job], _ = self.ask("GET", path)
        self.assertEqual((status, job["status"], job["output"]), (200, "running", "serving\n"))
        self.assertEqual(self.ask("GET", path, user=None)[0], 401)
        self.assertEqual(self.ask("POST", path, {"stop": 1}, user="bob@example.test")[0], 403)
        self.assertEqual(self.ask("POST", path, {"stop": "1"})[0], 400)
        self.assertEqual(self.ask("POST", path, {"stop": 7})[0], 409)
        self.assertEqual(self.ask("POST", path, {"stop": 1})[0], 202)
        self.gone(pid)
        self.provider.release.set()
        self.finished(task_id)
        self.assertEqual(self.ask("GET", path)[1][0]["status"], "stopped")
        self.assertIn("job 1 was stopped by the person", self.provider.seen[-1][-1]["text"])


if __name__ == "__main__":
    unittest.main()
