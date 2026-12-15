"""Questions are answered by reading the Host's copy of the code: no Sandbox, nothing run (ADR 0013)."""
import subprocess
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base


def no_sandbox():
    raise AssertionError("a question must not make a Sandbox")


class QuestionsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", name]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def service(self, *replies, new_sandbox=no_sandbox, **options):
        return TaskService(self.tmp / "events.db", ScriptedProvider(replies), new_sandbox, self.github, **options)

    def outputs(self, service, task_id):
        return [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]

    def test_a_question_lists_searches_and_reads_without_a_sandbox(self):
        service = self.service(base.call("list_files", path=""), base.call("search_code", pattern="HELLO"),
                               base.call("read_file", path="greeting.txt"), base.say("It greets."))
        task_id = service.submit(str(self.repo), "What does this do?", ask=True)
        task = service.task(task_id)
        self.assertEqual((task["status"], task["reason"]), ("answered", "It greets."))
        listed, found, read = self.outputs(service, task_id)
        self.assertEqual(listed, "greeting.txt")
        self.assertEqual(found, "greeting.txt:1:hello")
        self.assertEqual(read, "hello\n")
        [source] = [e for e in service.events(task_id) if e["type"] == "source"]
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, capture_output=True, text=True).stdout.strip()
        self.assertEqual(source["commit"], head)

    def test_a_question_runs_and_writes_nothing(self):
        marker = self.tmp / "marker"
        service = self.service(base.call("run_command", command=f"touch {marker}"),
                               base.call("write_file", path="greeting.txt", content="changed\n"), base.say("no"))
        task_id = service.submit(str(self.repo), "Run it", ask=True)
        for output in self.outputs(service, task_id):
            self.assertIn("a question only reads", output)
        self.assertFalse(marker.exists())
        self.assertEqual((self.repo / "greeting.txt").read_text(), "hello\n")

    def test_a_follow_up_reads_the_latest_code(self):
        service = self.service(base.say("one"), base.call("read_file", path="new.txt"), base.say("two"))
        task_id = service.submit(str(self.repo), "What is here?", ask=True)
        self.commit("new.txt", "fresh\n")
        service.follow_up(task_id, "And now?")
        self.assertEqual(self.outputs(service, task_id), ["fresh\n"])

    def test_a_question_does_not_wait_behind_a_coding_task(self):
        release, working = threading.Event(), threading.Event()

        class Held(ScriptedProvider):
            def complete(self, messages, tools):
                if any(m.get("text") == "Slow work" for m in messages):
                    working.set()
                    release.wait(60)
                    return base.say("done")
                return base.say("answer")

        service = TaskService(self.tmp / "events.db", Held([]), LocalSandbox, self.github, max_running=1)
        self.addCleanup(release.set)
        slow = service.submit(str(self.repo), "Slow work", wait=False)
        self.assertTrue(working.wait(30))
        asked = service.submit(str(self.repo), "Quick one?", ask=True)
        self.assertEqual(service.task(asked)["status"], "answered")
        self.assertEqual(service.task(slow)["status"], "running")
        release.set()  # let it end before the service is closed under it
        end = time.monotonic() + 60
        while service.task(slow)["status"] == "running" and time.monotonic() < end:
            time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
