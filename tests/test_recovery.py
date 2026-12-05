"""Tasks survive a killed Host, a lost Sandbox and a failing Provider."""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

from cloud_agent.events import EventLog
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.loop import NeedsPerson, SandboxLost
from cloud_agent.service import TaskService

from . import test_task_service as base
from .test_task_service import NO_TESTS, call, say

WRITE = call("write_file", path="greeting.txt", content="hello world\n")
DOWN = RuntimeError("provider is down")


class Seeing(ScriptedProvider):
    """Keeps what the model was last asked."""

    def complete(self, messages, tools):
        self.messages = messages
        return super().complete(messages, tools)


class RecoveryTest(unittest.TestCase):
    setUp_repo = base.TaskServiceTest.setUp

    def setUp(self):
        self.setUp_repo()
        self.db = self.tmp / "events.db"

    def kill_host(self, *replies, submit=True):
        """Run a Host in its own process until a reply or a command kills it."""
        done = subprocess.run(
            [sys.executable, "-m", "tests.crash_child", str(self.db), str(self.repo) if submit else "",
             json.dumps(replies)],
            cwd=Path(__file__).parent.parent, env={**os.environ, "TMPDIR": str(self.tmp)},
            capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, -9 if done.returncode < 0 else 9, done.stderr)

    def restart_host(self, *replies):
        provider = Seeing(replies)
        service = TaskService(self.db, provider, LocalSandbox, self.github)
        service.wait()
        return service, provider

    def only_task(self):
        [task_id] = EventLog(self.db).tasks()
        return task_id

    def count(self, service, task_id, type):
        return len([e for e in service.events(task_id) if e["type"] == type])

    def test_a_killed_task_resumes_with_its_code_changes(self):
        self.kill_host(NO_TESTS, WRITE, "die")
        service, _ = self.restart_host(say("Greeted the world."))
        task = service.task(self.only_task())
        self.assertEqual(task["status"], "pull_request_opened", task)
        [pr] = self.github.pull_requests
        self.assertIn("+hello world", pr["patch"])

    def test_an_interrupted_command_is_reported_and_not_run_again(self):
        marker = self.tmp / "marker"
        dangerous = call("run_command", command=f"echo ran >> {marker}; kill -9 $PPID")
        dangerous["tool_calls"].append({"id": "next", "name": "run_command",
                                        "input": {"command": f"echo next >> {marker}"}})
        self.kill_host(NO_TESTS, dangerous)
        service, provider = self.restart_host(say("nothing to do"))
        self.assertEqual(marker.read_text(), "ran\n")
        self.assertEqual(service.task(self.only_task())["status"], "no_changes")
        interrupted, skipped = [m["output"] for m in provider.messages if m["role"] == "tool"][-2:]
        self.assertIn("interrupted", interrupted)
        self.assertIn("not run", skipped)

    def test_a_task_is_resumed_at_most_twice_and_then_paused_with_the_reason(self):
        self.kill_host(NO_TESTS, WRITE, "die")
        self.kill_host("die", submit=False)
        self.kill_host("die", submit=False)
        service, _ = self.restart_host(say("never asked"))
        task_id = self.only_task()
        task = service.task(task_id)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("Host stopped", task["reason"])
        self.assertEqual(self.count(service, task_id, "attempt"), 3)
        self.assertEqual(self.github.pull_requests, [])

    def test_a_task_stopped_with_ctrl_c_is_resumed_by_the_next_start(self):
        with self.assertRaises(KeyboardInterrupt):
            self.run_task(WRITE, KeyboardInterrupt())
        task_id = self.only_task()
        service, _ = self.restart_host(say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))

    def test_a_failing_provider_is_retried_in_a_new_sandbox(self):
        service, task_id = self.run_task(WRITE, DOWN, say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("+hello world", self.github.pull_requests[0]["patch"])

    def run_task(self, *replies):
        service = TaskService(self.db, ScriptedProvider([NO_TESTS, *replies]), LocalSandbox, self.github)
        return service, service.submit(str(self.repo), "Greet the world")

    def test_a_provider_that_stays_down_pauses_the_task(self):
        service, task_id = self.run_task(WRITE, DOWN, DOWN, DOWN, say("never asked"))
        task = service.task(task_id)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("provider is down", task["reason"])
        self.assertEqual(self.count(service, task_id, "attempt"), 3)

    def test_a_refusal_that_needs_a_person_pauses_at_once(self):
        service, task_id = self.run_task(NeedsPerson("bad key"), say("never asked"))
        task = service.task(task_id)
        self.assertEqual((task["status"], self.count(service, task_id, "attempt")), ("paused", 1), task)
        self.assertIn("bad key", task["reason"])

    def test_a_person_can_resume_a_paused_task(self):
        _, task_id = self.run_task(WRITE, NeedsPerson("empty balance"))
        service = TaskService(self.db, ScriptedProvider([say("done")]), LocalSandbox, self.github)
        service.resume(task_id)
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("+hello world", self.github.pull_requests[0]["patch"])
        with self.assertRaises(ValueError):
            service.resume(task_id)

    def test_the_testing_rules_survive_a_restart(self):
        (self.repo / ".gitignore").write_text("*.tmp\n")
        self.commit("ignore")
        replies = [call("declare_tests", command="grep -c . greeting.txt"),
                   call("write_check_test", path="check.tmp", content="world\n",
                        command="grep -q -f check.tmp greeting.txt"),
                   WRITE, DOWN, call("declare_tests", command="true"), say("done")]
        service = TaskService(self.db, ScriptedProvider(replies), LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet the world")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        outputs = [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]
        self.assertIn("already declared", outputs[-1])
        self.assertEqual(self.count(service, task_id, "baseline"), 1)
        [pr] = self.github.pull_requests
        self.assertNotIn("check.tmp", pr["patch"])
        self.assertIn("grep -q -f check.tmp", pr["body"])

    def test_work_resumes_on_the_commit_it_started_from(self):
        test = self

        class Moving(ScriptedProvider):
            def complete(self, messages, tools):
                reply = super().complete(messages, tools)
                if isinstance(reply, Exception):
                    (test.repo / "later.txt").write_text("later\n")
                    test.commit("later")
                return reply

        service = TaskService(self.db, Moving([NO_TESTS, WRITE, DOWN, call("run_command", command="ls"),
                                               say("done")]), LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet the world")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        listed = [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"][-1]
        self.assertNotIn("later.txt", listed)

    def test_binary_and_non_utf8_changes_are_restored(self):
        make = call("run_command", command=r"printf '\000\001' > blob.bin; printf 'caf\351\n' > latin.txt")
        service, task_id = self.run_task(make, DOWN, call("run_command", command="wc -c blob.bin latin.txt"),
                                         say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        counted = [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"][-1]
        self.assertRegex(counted, r"2 blob\.bin\s+5 latin\.txt")

    def test_a_lost_sandbox_is_replaced(self):
        made = []

        class Fragile(LocalSandbox):
            def run(self, command, timeout=120):
                if command == "fall" and len(made) == 1:
                    raise SandboxLost("the Sandbox is gone")
                return super().run(command, timeout)

            def __enter__(self):
                made.append(self)
                return super().__enter__()

        service = TaskService(self.db, ScriptedProvider([NO_TESTS, WRITE, call("run_command", command="fall"),
                                                         say("done")]), Fragile, self.github)
        task_id = service.submit(str(self.repo), "Greet the world")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual(len(made), 2)

    def test_only_one_host_may_use_an_event_log(self):
        self.restart_host()
        done = subprocess.run(
            [sys.executable, "-m", "tests.crash_child", str(self.db), "", "[]"],
            cwd=Path(__file__).parent.parent, capture_output=True, text=True, timeout=60)
        self.assertIn("another service", done.stderr)

    def commit(self, message):
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", message]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)


if __name__ == "__main__":
    unittest.main()
