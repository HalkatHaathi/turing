"""Risky commands wait for the creator's approval, through the Task service."""
import time
import unittest
from unittest import mock

from cloud_agent import loop
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.risky import RiskyList, needs_approval
from cloud_agent.service import TaskService

from . import test_task_service as base

REMOVE = base.call("run_command", command="rm greeting.txt")


class ApprovalTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies, risky=None, creator="alice"):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, *replies]), LocalSandbox,
                              self.github, risky=risky or RiskyList(self.tmp / "events.db"))
        return service, service.submit(str(self.repo), "Tidy", wait=False, creator=creator)

    def until(self, service, task_id, condition):
        deadline = time.monotonic() + 30
        while not condition(service.task(task_id)):
            self.assertLess(time.monotonic(), deadline, service.task(task_id))
            time.sleep(0.05)

    def test_the_classifier(self):
        kept = {"greeting.txt", "src/app.py"}
        for command in ("rm greeting.txt", "rm -rf src", "rm *", 'rm "$FILE"', "bash -c 'rm greeting.txt'",
                        "cd src && rm app.py", "git reset --hard", "git clean -fd", "git push --force origin x",
                        "psql -c 'DROP TABLE users'", "find . -name '*.py' -delete", "ls | xargs rm",
                        "rm 'unbalanced", "git checkout .", "echo hi\nrm greeting.txt", "ls\nrm src/app.py",
                        "cat <<E\nhi\nE\nrm greeting.txt", "cat `rm greeting.txt`", "echo $(rm greeting.txt)",
                        "rm /workspace/repo/greeting.txt", "rm ./greeting.txt", "rm src/../greeting.txt",
                        "mv new.txt greeting.txt", "mv greeting.txt gone.txt", "cp new.txt src/app.py",
                        "x" * 6000):
            self.assertTrue(needs_approval(command, kept), command)
        for command in ("echo hi", "ls -la", "python -m unittest", "rm scratch.txt", "rm -rf build/",
                        "rm /tmp/x", "git status", "git commit -am done", "echo rm", "echo hi\nrm scratch.txt",
                        "mv new.txt other.txt", "cp greeting.txt copy.txt", "rm /workspace/repo/scratch.txt"):
            self.assertFalse(needs_approval(command, kept), command)

    def test_a_pattern_that_could_hang_a_task_is_refused(self):
        risky = RiskyList(self.tmp / "events.db")
        for pattern in (r"(a+)+$", r"(\w+\s?)+$", r"(.*)*x"):
            with self.assertRaises(ValueError, msg=pattern):
                risky.set("alice", [pattern])

    def test_the_real_defaults_apply_when_no_list_is_given(self):
        from cloud_agent import risky
        with mock.patch.object(loop, "DEFAULTS", risky.DEFAULTS):
            service = TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, REMOVE, base.say("done")]),
                                  LocalSandbox, self.github)
            task_id = service.submit(str(self.repo), "Tidy", wait=False)  # no creator, no list: the CLI's case
            self.until(service, task_id, lambda t: t["pending_approval"])
            service.approve(task_id, False)
            self.until(service, task_id, lambda t: t["status"] == "no_changes")

    def test_a_request_the_agent_no_longer_waits_for_is_not_left_pending(self):
        with mock.patch.object(loop, "APPROVAL_WAIT", 0.3):
            service, task_id = self.start(REMOVE, base.say("done"))
            self.until(service, task_id, lambda t: t["status"] == "paused")
        self.assertTrue(service.task(task_id)["pending_approval"])
        service.log.append(task_id, "tool_result", id=service.task(task_id)["pending_approval"]["id"], output="x")
        self.assertIsNone(service.task(task_id)["pending_approval"])

    def test_a_safe_command_just_runs(self):
        service, task_id = self.start(base.call("run_command", command="echo hi"), base.say("done"))
        self.until(service, task_id, lambda t: t["status"] == "no_changes")
        self.assertNotIn("approval_requested", [e["type"] for e in service.events(task_id)])

    def test_deleting_a_file_that_existed_waits_and_runs_once_approved(self):
        service, task_id = self.start(REMOVE, base.say("done"))
        self.until(service, task_id, lambda t: t["pending_approval"])
        task = service.task(task_id)
        self.assertEqual(task["status"], "running")
        self.assertEqual(task["pending_approval"]["command"], "rm greeting.txt")
        service.approve(task_id, True)
        self.until(service, task_id, lambda t: t["status"] == "pull_request_opened")
        self.assertIsNone(service.task(task_id)["pending_approval"])
        self.assertIn("-hello", self.github.pull_requests[0]["patch"])

    def test_a_refusal_is_told_to_the_agent_and_nothing_is_deleted(self):
        service, task_id = self.start(REMOVE, base.say("done"))
        self.until(service, task_id, lambda t: t["pending_approval"])
        service.approve(task_id, False)
        self.until(service, task_id, lambda t: t["status"] == "no_changes")
        outputs = [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]
        self.assertTrue(outputs[1].startswith("not run: the person refused"), outputs)

    def test_a_file_the_agent_created_is_deleted_freely(self):
        service, task_id = self.start(base.call("write_file", path="scratch.txt", content="x"),
                                      base.call("run_command", command="rm scratch.txt"), base.say("done"))
        self.until(service, task_id, lambda t: t["status"] == "no_changes")
        self.assertNotIn("approval_requested", [e["type"] for e in service.events(task_id)])

    def test_an_unanswered_request_pauses_the_task_and_stays_pending_until_answered(self):
        with mock.patch.object(loop, "APPROVAL_WAIT", 0.3):
            service, task_id = self.start(REMOVE, base.say("done"))
            self.until(service, task_id, lambda t: t["status"] == "paused")
        task = service.task(task_id)
        self.assertIn("approval", task["reason"])
        self.assertEqual(task["pending_approval"]["command"], "rm greeting.txt")
        service.approve(task_id, True)  # continues the paused Task
        self.until(service, task_id, lambda t: t["status"] == "pull_request_opened")
        self.assertIn("-hello", self.github.pull_requests[0]["patch"])

    def test_only_a_pending_request_can_be_answered(self):
        service, task_id = self.start(base.say("done"))
        self.until(service, task_id, lambda t: t["status"] == "no_changes")
        with self.assertRaises(ValueError):
            service.approve(task_id, True)

    def test_stop_ends_a_task_that_is_waiting(self):
        service, task_id = self.start(REMOVE, base.say("done"))
        self.until(service, task_id, lambda t: t["pending_approval"])
        service.stop(task_id)
        self.until(service, task_id, lambda t: t["status"] == "stopped")

    def test_each_person_edits_their_own_list(self):
        risky = RiskyList(self.tmp / "events.db")
        self.assertIn(r"\brm\b", risky.get("alice"))  # the defaults until she changes them
        risky.set("alice", [r"\bnpm\s+publish\b"])
        self.assertEqual(risky.get("alice"), [r"\bnpm\s+publish\b"])
        self.assertEqual(risky.get("bob"), risky.get("carol"))
        with self.assertRaises(ValueError):
            risky.set("alice", ["("])  # not a pattern
        service, task_id = self.start(base.call("run_command", command="npm publish"), base.say("done"),
                                      risky=risky)
        self.until(service, task_id, lambda t: t["pending_approval"])
        service.approve(task_id, False)
        self.until(service, task_id, lambda t: t["status"] == "no_changes")
        # her list no longer mentions rm, so for her it runs without asking
        service.close()
        service, task_id = self.start(REMOVE, base.say("done"), risky=risky)
        self.until(service, task_id, lambda t: t["status"] == "pull_request_opened")


if __name__ == "__main__":
    unittest.main()
