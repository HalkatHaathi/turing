"""What the Devin-style pages need from the service: times, diffs, questions that change nothing, schedules."""
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web


class SeesTools(ScriptedProvider):
    def __init__(self, replies):
        super().__init__(replies)
        self.tools = []
        self.systems = []

    def complete(self, messages, tools):
        self.tools.append([t["name"] for t in tools])
        self.systems.append(messages[0]["text"])
        return super().complete(messages, tools)


class SessionsApiTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def serve(self, service):
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda r, person=None: True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def test_tasks_carry_the_times_they_were_made_and_last_changed(self):
        before = time.time()
        service = TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, base.say("x")]), LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet")
        task = service.task(task_id)
        self.assertTrue(before - 1 <= task["created"] <= task["updated"] <= time.time() + 1)

    def test_the_diff_of_a_task_is_served_and_the_pull_request_knows_its_size(self):
        service = TaskService(self.tmp / "events.db", ScriptedProvider(
            [base.NO_TESTS, base.call("write_file", path="greeting.txt", content="hello world\n"), base.say("done")]),
            LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet", creator="alice@example.test")
        self.serve(service)
        task = self.ask("GET", f"/api/tasks/{task_id}")[1]
        self.assertEqual((task["added"], task["removed"]), (1, 1))
        status, changes, _ = self.ask("GET", f"/api/tasks/{task_id}/changes")
        self.assertEqual(status, 200)
        self.assertIn("+hello world", changes["patch"])

    def test_a_question_is_answered_without_changing_anything(self):
        provider = SeesTools([base.say("It greets.")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "What does this do?", ask=True)
        task = service.task(task_id)
        self.assertEqual((task["status"], task["kind"], task["reason"]), ("answered", "ask", "It greets."))
        self.assertEqual(self.github.pull_requests, [])
        self.assertNotIn("write_file", provider.tools[0])
        self.assertIn("question", provider.systems[0])

    def test_a_question_takes_follow_up_questions(self):
        provider = SeesTools([base.say("It greets."), base.say("In English.")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "What does this do?", ask=True)
        service.follow_up(task_id, "In what language?")
        task = service.task(task_id)
        self.assertEqual((task["status"], task["reason"]), ("answered", "In English."))
        self.assertEqual(self.github.pull_requests, [])

    def test_a_schedule_starts_a_task_when_it_is_due_and_not_before(self):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, base.say("x")] * 3),
                              LocalSandbox, self.github)
        auto = service.automations.add("alice@example.test", "Daily greeting", str(self.repo), "Greet", every_minutes=60,
                                       now=1000.0)
        self.assertEqual(service.run_due(now=1000.0 + 59 * 60), [])
        [task_id] = service.run_due(now=1000.0 + 61 * 60, wait=True)
        self.assertEqual(service.task(task_id)["creator"], "alice@example.test")
        self.assertEqual(service.run_due(now=1000.0 + 62 * 60), [])  # not twice for one period
        self.assertEqual(len(service.run_due(now=1000.0 + 125 * 60, wait=True)), 1)
        service.automations.remove("alice@example.test", auto)
        self.assertEqual(service.run_due(now=1000.0 + 500 * 60), [])

    def test_schedules_are_a_persons_own(self):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([]), LocalSandbox, self.github)
        self.serve(service)
        status, made, _ = self.ask("POST", "/api/automations",
                                   {"name": "Nightly", "repo": "o/r", "request": "Look around", "every": "day"})
        self.assertEqual(status, 201, made)
        bob = "bob@example.test"
        self.assertEqual(self.ask("GET", "/api/automations", user=bob)[1], [])
        [mine] = self.ask("GET", "/api/automations")[1]
        self.assertEqual((mine["name"], mine["every_minutes"]), ("Nightly", 1440))
        self.assertEqual(self.ask("POST", f"/api/automations/{mine['id']}/remove", {}, user=bob)[0], 404)
        self.assertEqual(self.ask("POST", "/api/automations", {"name": "x", "repo": "../etc", "request": "y",
                                                               "every": "day"})[0], 400)
        self.assertEqual(self.ask("POST", f"/api/automations/{mine['id']}/remove", {})[0], 200)
        self.assertEqual(self.ask("GET", "/api/automations")[1], [])


if __name__ == "__main__":
    unittest.main()
