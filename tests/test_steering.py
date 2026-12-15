"""Stopping a Task and sending it messages while it works, through the Task service."""
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base


class Gated(ScriptedProvider):
    """Holds the model call numbered `at` (from 0) until the test lets it go; keeps what each call saw."""

    def __init__(self, replies, at):
        super().__init__(replies)
        self.at, self.calls = at, 0
        self.entered, self.release = threading.Event(), threading.Event()
        self.seen = []

    def complete(self, messages, tools):
        number, self.calls = self.calls, self.calls + 1
        self.seen.append(messages)
        if number == self.at:
            self.entered.set()
            self.release.wait(30)
        return super().complete(messages, tools)


class SteeringTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, provider, **options):
        self.addCleanup(provider.release.set)
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github, **options)
        return service, service.submit(str(self.repo), "Greet", wait=False)

    def until(self, service, task_id, *statuses):
        deadline = time.monotonic() + 30
        while service.task(task_id)["status"] not in statuses:
            self.assertLess(time.monotonic(), deadline, service.task(task_id))
            time.sleep(0.05)

    def test_stop_ends_the_task_without_asking_the_model_again(self):
        provider = Gated([base.NO_TESTS, base.call("write_file", path="a.txt", content="x"), base.say("done")], at=1)
        service, task_id = self.start(provider)
        self.assertTrue(provider.entered.wait(30))
        service.stop(task_id)
        provider.release.set()
        self.until(service, task_id, "stopped")
        self.assertEqual(provider.calls, 2)
        self.assertEqual(self.github.pull_requests, [])
        with self.assertRaises(ValueError):
            service.stop(task_id)

    def test_a_queued_task_that_is_stopped_never_starts(self):
        provider = Gated([base.NO_TESTS, base.say("done")], at=0)
        service, first = self.start(provider, max_running=1)
        second = service.submit(str(self.repo), "Other", wait=False)
        self.assertTrue(provider.entered.wait(30))
        self.assertEqual(service.task(second)["status"], "queued")
        service.stop(second)
        provider.release.set()
        self.until(service, first, "no_changes")
        self.until(service, second, "stopped")
        self.assertNotIn("attempt", [e["type"] for e in service.events(second)])

    def test_a_message_is_read_before_the_next_step(self):
        writes = {"text": "", "tool_calls": [
            {"id": "w1", "name": "write_file", "input": {"path": "a.txt", "content": "x"}},
            {"id": "w2", "name": "write_file", "input": {"path": "b.txt", "content": "y"}}]}
        provider = Gated([base.NO_TESTS, writes, base.say("Understood.")], at=1)
        service, task_id = self.start(provider)
        self.assertTrue(provider.entered.wait(30))
        service.message(task_id, "Actually, leave the files alone")
        provider.release.set()
        self.until(service, task_id, "no_changes")
        outputs = [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]
        self.assertTrue(all(o.startswith("not run") for o in outputs[1:]), outputs)
        last = provider.seen[-1]
        self.assertIn("leave the files alone", last[-1]["text"])
        self.assertEqual(last[-1]["role"], "user")
        self.assertEqual([m["role"] for m in last[-3:-1]], ["tool", "tool"])  # every call answered first

    def test_a_message_during_a_command_is_read_while_it_runs_on(self):
        provider = Gated([base.NO_TESTS, base.call("run_command", command="sleep 20"), base.say("ok"),
                          base.say("ok")], at=99)
        service, task_id = self.start(provider)
        deadline = time.monotonic() + 30
        while "run_command" not in str(service.events(task_id)) or \
                [e["type"] for e in service.events(task_id)][-1] != "tool_started":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        service.message(task_id, "hello")
        self.until(service, task_id, "no_changes")
        roles = [m["role"] for m in provider.seen[2]]
        self.assertEqual(roles[-3:], ["assistant", "tool", "user"])
        self.assertIn("background as job 1", provider.seen[2][-2]["output"])

    def during_the_tests(self, *replies):
        provider = Gated([base.call("declare_tests", command="sleep 3"), *replies], at=99)
        service, task_id = self.start(provider)
        deadline = time.monotonic() + 30
        while not any(e["type"] == "reply" and not e["tool_calls"] and e["text"] == "done"
                      for e in service.events(task_id)):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        return provider, service, task_id

    def test_a_message_sent_during_the_tests_is_still_read_before_finishing(self):
        provider, service, task_id = self.during_the_tests(
            base.call("write_file", path="a.txt", content="x"), base.say("done"), base.say("Read it."))
        service.message(task_id, "also mention the weather")
        self.until(service, task_id, "pull_request_opened")
        self.assertIn("also mention the weather", provider.seen[-1][-1]["text"])
        self.assertTrue(self.github.pull_requests[0]["body"].startswith("Read it."))

    def test_stop_during_the_tests_opens_no_pull_request_and_keeps_the_work_as_a_draft(self):
        _, service, task_id = self.during_the_tests(
            base.call("write_file", path="a.txt", content="x"), base.say("done"))
        service.stop(task_id)
        self.until(service, task_id, "stopped")
        self.assertEqual(self.github.pull_requests, [])
        self.assertTrue(service.task(task_id)["draft_available"])

    def test_messages_need_a_task_at_work_and_some_words(self):
        provider = Gated([base.NO_TESTS, base.say("done")], at=99)
        service, task_id = self.start(provider)
        self.until(service, task_id, "no_changes")
        with self.assertRaises(ValueError):
            service.message(task_id, "late")
        provider = Gated([base.NO_TESTS, base.say("done")], at=0)
        service, task_id = self.start(provider)
        with self.assertRaises(ValueError):
            service.message(task_id, "   ")


if __name__ == "__main__":
    unittest.main()
