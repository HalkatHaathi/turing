"""Sandbox time limits, Continue, and follow-up work on a pull request."""
import subprocess
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.loop import SandboxLost
from cloud_agent.service import TaskService

from . import test_task_service as base
from .test_task_service import NO_TESTS, call, say

WRITE = call("write_file", path="greeting.txt", content="hello world\n")
MINUTE = 60


class Clock:
    now = 0

    def __call__(self):
        return self.now


class Timed(ScriptedProvider):
    """A reply given as (minutes, reply) takes that long; what the model was asked is kept."""

    def __init__(self, replies, clock):
        super().__init__(replies)
        self.clock, self.asked = clock, []

    def complete(self, messages, tools):
        self.asked.append((messages, tools))
        reply = super().complete(messages, tools)
        if isinstance(reply, tuple):
            self.clock.now += reply[0] * MINUTE
            reply = reply[1]
            if isinstance(reply, BaseException):
                raise reply
        return reply


class LifetimeTest(unittest.TestCase):
    setUp_repo = base.TaskServiceTest.setUp

    def setUp(self):
        self.setUp_repo()
        self.clock = Clock()

    def run_task(self, *replies, sandbox=LocalSandbox):
        self.provider = Timed([NO_TESTS, *replies], self.clock)
        service = TaskService(self.tmp / "events.db", self.provider, sandbox, self.github, clock=self.clock)
        return service, service.submit(str(self.repo), "Greet the world")

    def say_next(self, *replies):
        self.provider.replies = iter(replies)
        self.provider.asked.clear()

    def of(self, service, task_id, type):
        return [e for e in service.events(task_id) if e["type"] == type]

    def asked_text(self, index=0):
        return "\n".join(m.get("text") or m.get("output") or "" for m in self.provider.asked[index][0])

    def test_at_80_minutes_a_handoff_note_is_saved_and_the_task_pauses(self):
        service, task_id = self.run_task((81, WRITE), say("Greeting changed; nothing else remains."))
        task = service.task(task_id)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("time limit", task["reason"])
        [note] = self.of(service, task_id, "handoff")
        self.assertEqual(note["text"], "Greeting changed; nothing else remains.")
        self.assertEqual(self.of(service, task_id, "tool_started")[1:], [], "the late write did not run")
        self.assertEqual(self.github.pull_requests, [])

    def test_continue_starts_a_fresh_sandbox_with_the_note_and_the_changes(self):
        service, task_id = self.run_task(WRITE, (81, call("read_file", path="greeting.txt")), say("NOTE-123"))
        self.assertEqual(service.task(task_id)["status"], "paused")
        self.say_next(say("done"))
        service.resume(task_id)
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("NOTE-123", self.asked_text())
        self.assertIn("hello world", self.asked_text(), "the call left open at the limit ran on continuing")
        self.assertIn("+hello world", self.github.pull_requests[0]["patch"])
        self.assertEqual(len(self.of(service, task_id, "sandbox_ready")), 2)

    def test_the_limit_is_checked_between_the_calls_of_one_reply(self):
        clock = self.clock

        class Slow(LocalSandbox):
            def run(self, command, timeout=120):
                if "slow" in command:
                    clock.now += 81 * MINUTE
                return super().run(command, timeout)

        two = call("run_command", command="slow")
        two["tool_calls"].append({"id": "second", "name": "write_file",
                                  "input": {"path": "late.txt", "content": "x"}})
        service, task_id = self.run_task(two, say("note"), sandbox=Slow)
        self.assertEqual(service.task(task_id)["status"], "paused")
        self.assertNotIn("second", [e["id"] for e in self.of(service, task_id, "tool_started")])
        roles = [m["role"] for m in self.provider.asked[-1][0]]
        self.assertEqual(roles[-3:], ["tool", "tool", "user"], "every call is answered when asking for the note")

    def test_a_task_still_pauses_when_no_note_can_be_had(self):
        service, task_id = self.run_task((81, WRITE), RuntimeError("down"))
        self.assertEqual(service.task(task_id)["status"], "paused", service.task(task_id))
        self.assertEqual(self.of(service, task_id, "handoff")[0]["text"], "")

    def test_a_sandbox_lost_at_the_limit_pauses_instead_of_being_replaced(self):
        service, task_id = self.run_task((91, SandboxLost("gone")), say("never asked"))
        task = service.task(task_id)
        self.assertEqual((task["status"], len(self.of(service, task_id, "attempt"))), ("paused", 1), task)
        self.assertIn("time limit", task["reason"])
        self.assertEqual(self.of(service, task_id, "handoff")[0]["text"], "never asked")

    def test_there_is_no_step_cap_only_the_time_limit(self):
        look = call("read_file", path="greeting.txt")
        service, task_id = self.run_task(*[look] * 150, (81, look), say("note"))
        self.assertEqual(service.task(task_id)["status"], "paused", service.task(task_id))
        self.assertEqual(len(self.of(service, task_id, "reply")), 152)

    def test_an_agent_finishing_after_80_minutes_is_verified_after_continuing(self):
        service, task_id = self.run_task(WRITE, (81, say("done")), say("note"))
        self.assertEqual(service.task(task_id)["status"], "paused", service.task(task_id))
        self.say_next(say("never asked"))
        service.resume(task_id)
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual(self.provider.asked, [])

    def test_a_handoff_note_is_passed_on_once(self):
        service, task_id = self.run_task(WRITE, (81, call("read_file", path="greeting.txt")), say("NOTE-123"))
        self.say_next(RuntimeError("down"), say("done"))
        service.resume(task_id)
        self.assertEqual(self.asked_text(1).count("NOTE-123"), 1)

    def valid(self, messages):
        """Every tool call is answered before anyone else speaks."""
        waiting = 0
        for message in messages:
            if message["role"] == "tool":
                waiting -= 1
            else:
                self.assertEqual(waiting, 0, [m["role"] for m in messages])
                waiting = len(message.get("tool_calls") or [])

    def test_calls_left_open_by_failed_work_do_not_spoil_a_follow_up(self):
        broken = []

        class Fragile(LocalSandbox):
            def run(self, command, timeout=120):
                if "fall" in command:
                    broken.append(True)
                    raise SandboxLost("gone")
                return super().run(command, timeout)

        service, task_id = self.run_task(WRITE, say("done"), sandbox=Fragile)
        checkout = self.github.checkout

        def closed_after_a_fall(repo, branch=None):
            if broken:
                raise ValueError("closed")
            return checkout(repo, branch)

        self.github.checkout = closed_after_a_fall
        self.say_next(call("run_command", command="fall"))
        service.follow_up(task_id, "one")
        self.assertEqual(service.task(task_id)["status"], "failed", service.task(task_id))
        broken.clear()
        self.say_next(say("nothing"))
        service.follow_up(task_id, "two")
        self.valid(self.provider.asked[0][0])

    def test_failed_work_carries_on_with_its_changes(self):
        broken = []

        class Fragile(LocalSandbox):
            def run(self, command, timeout=120):
                if "fall" in command:
                    broken.append(True)
                    raise SandboxLost("gone")
                return super().run(command, timeout)

        checkout = self.github.checkout

        def closed_after_a_fall(repo, branch=None):
            if broken:
                raise ValueError("closed")
            return checkout(repo, branch)

        self.github.checkout = closed_after_a_fall
        service, task_id = self.run_task(WRITE, call("run_command", command="fall"), sandbox=Fragile)
        self.assertEqual(service.task(task_id)["status"], "failed", service.task(task_id))
        broken.clear()
        self.say_next(say("done"))
        service.follow_up(task_id, "carry on")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        [pr] = self.github.pull_requests
        self.assertIn("+hello world", pr["patch"])
        self.assertEqual(pr["title"], "Greet the world")
        self.assertIn("ended before a pull request", self.asked_text())

    def test_saved_work_that_no_longer_fits_the_branch_is_dropped_not_stuck(self):
        service, task_id = self.opened()
        push = self.github.push

        def lands_then_raises(*args, **named):
            push(*args, **named)
            raise RuntimeError("answer lost")

        self.github.push = lands_then_raises
        self.say_next(call("write_file", path="more.txt", content="more\n"), say("Added."))
        service.follow_up(task_id, "Add more")
        self.github.push = push
        self.say_next(say("It is there."))
        service.follow_up(task_id, "Check")
        task = service.task(task_id)
        self.assertEqual(task["status"], "no_changes", task)
        self.assertIn("could not be applied", self.asked_text())

    def test_a_follow_up_measures_failures_against_the_branch_as_it_is(self):
        (self.repo / "test.sh").write_text('grep -q world greeting.txt || { echo "FAIL: greets"; exit 1; }\n')
        self.commit("tests")
        self.provider = Timed([call("declare_tests", command="sh test.sh"), WRITE, say("fixed")], self.clock)
        service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github, clock=self.clock)
        task_id = service.submit(str(self.repo), "Greet the world")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.say_next(call("write_file", path="greeting.txt", content="bye\n"), *[say("done")] * 5)
        service.follow_up(task_id, "Say bye")
        self.assertEqual(service.task(task_id)["status"], "unfinished", service.task(task_id))

    def commit(self, message):
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", message]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def opened(self):
        service, task_id = self.run_task(WRITE, say("Greeted the world."))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        return service, task_id

    def test_a_follow_up_adds_a_commit_to_the_same_pull_request(self):
        service, task_id = self.opened()
        url = service.task(task_id)["pull_request"]
        self.say_next(call("run_command", command="cat greeting.txt"),
                      call("write_file", path="more.txt", content="more\n"), say("Added more."))
        service.follow_up(task_id, "Also add more.txt")
        task = service.task(task_id)
        self.assertEqual((task["status"], task["pull_request"]), ("pull_request_opened", url), task)
        self.assertEqual(len(self.github.pull_requests), 1)
        [push] = self.github.pushes
        self.assertEqual(push["branch"], f"agent/{task_id}")
        self.assertIn("more.txt", push["patch"])
        self.assertNotIn("greeting.txt", push["patch"], "only what the follow-up changed")
        self.assertTrue(push["message"].startswith("Also add more.txt"), push["message"])
        self.assertIn("Greet the world", self.asked_text())
        self.assertIn("Also add more.txt", self.asked_text())
        self.assertIn("hello world", self.asked_text(1), "the new Sandbox holds the pull request branch")
        self.say_next(call("write_file", path="third.txt", content="3\n"), say("Third."))
        service.follow_up(task_id, "A third")
        self.assertEqual(len(self.github.pushes), 2, service.task(task_id))
        self.assertNotIn("more.txt", self.github.pushes[1]["patch"])

    def test_a_follow_up_needs_a_task_at_rest_and_something_to_do(self):
        service, task_id = self.run_task((81, WRITE), say("note"))
        with self.assertRaises(ValueError):  # paused: it is continued instead
            service.follow_up(task_id, "more")
        service, task_id = self.opened()
        with self.assertRaises(ValueError):
            service.follow_up(task_id, "  ")

    def test_a_follow_up_with_nothing_to_change_keeps_the_pull_request(self):
        service, task_id = self.opened()
        self.say_next(say("It already does that."))
        service.follow_up(task_id, "Check the greeting")
        task = service.task(task_id)
        self.assertEqual(task["status"], "no_changes", task)
        self.assertTrue(task["pull_request"])

    def test_a_follow_up_is_retried_and_continued_like_any_work(self):
        service, task_id = self.opened()
        self.say_next(call("write_file", path="more.txt", content="more\n"), RuntimeError("down"),
                      (81, call("read_file", path="more.txt")), say("note"))
        service.follow_up(task_id, "Add more")
        self.assertEqual(service.task(task_id)["status"], "paused", service.task(task_id))
        self.say_next(say("done"))
        service.resume(task_id)
        task = service.task(task_id)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertIn("more.txt", self.github.pushes[0]["patch"])

    def test_a_follow_up_that_cannot_be_pushed_keeps_its_work_for_the_next_one(self):
        service, task_id = self.opened()
        push, self.github.push = self.github.push, lambda *a, **k: (_ for _ in ()).throw(RuntimeError("rejected"))
        self.say_next(call("write_file", path="more.txt", content="more\n"), say("Added."))
        service.follow_up(task_id, "Add more")
        task = service.task(task_id)
        self.assertEqual((task["status"], task["draft_available"]), ("failed", False), task)
        self.assertIn("rejected", task["reason"])
        self.github.push = push
        self.say_next(say("Added."))
        service.follow_up(task_id, "Try again")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("more.txt", self.github.pushes[0]["patch"])


if __name__ == "__main__":
    unittest.main()
