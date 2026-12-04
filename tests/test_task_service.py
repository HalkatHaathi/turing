import subprocess
import tempfile
import unittest
from pathlib import Path

from cloud_agent.fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from cloud_agent.service import TaskService


def call(name, **input):
    return {"text": "", "tool_calls": [{"id": name, "name": name, "input": input}]}


def say(text):
    return {"text": text, "tool_calls": []}


class TaskServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        (self.repo / "greeting.txt").write_text("hello\n")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "init"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        self.github = RecordingGitHub()

    def service(self, *replies):
        return TaskService(self.tmp / "events.db", ScriptedProvider(replies), LocalSandbox, self.github)

    def run_task(self, *replies):
        service = self.service(*replies)
        task_id = service.submit(str(self.repo), "Greet the world")
        return service, task_id

    def outputs(self, service, task_id):
        return [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]

    def test_task_opens_a_pull_request_with_the_agents_changes(self):
        service, task_id = self.run_task(
            call("write_file", path="greeting.txt", content="hello world\n"),
            say("Changed the greeting."),
        )
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened")
        [pr] = self.github.pull_requests
        self.assertIn("+hello world", pr["patch"])
        self.assertEqual(pr["body"], "Changed the greeting.")
        self.assertEqual(service.task(task_id)["pull_request"], pr["url"])
        self.assertEqual((self.repo / "greeting.txt").read_text(), "hello\n")

    def test_agent_reads_files_and_runs_commands(self):
        service, task_id = self.run_task(
            call("read_file", path="greeting.txt"),
            call("run_command", command="echo made > new.txt; cat new.txt; exit 3"),
            say("done"),
        )
        read, ran = self.outputs(service, task_id)
        self.assertEqual(read, "hello\n")
        self.assertEqual(ran, "exit code 3\nmade\n")
        self.assertIn("new.txt", self.github.pull_requests[0]["patch"])

    def test_changes_the_agent_commits_itself_still_reach_the_pull_request(self):
        self.run_task(
            call("run_command", command="echo bye >> greeting.txt && "
                 "git -c user.name=a -c user.email=a@example.test commit -qam mine"),
            say("done"),
        )
        self.assertIn("+bye", self.github.pull_requests[0]["patch"])

    def test_bad_tool_calls_are_reported_to_the_agent(self):
        service, task_id = self.run_task(
            call("read_file", path="../../etc/hosts"),
            call("write_file", path="x"),
            call("launch_rocket"),
            say("done"),
        )
        for output in self.outputs(service, task_id):
            self.assertTrue(output.startswith("error:"), output)
        self.assertEqual(service.task(task_id)["status"], "no_changes")
        self.assertEqual(self.github.pull_requests, [])

    def test_no_changes_opens_no_pull_request_and_says_why(self):
        service, task_id = self.run_task(say("Nothing to do."))
        task = service.task(task_id)
        self.assertEqual((task["status"], task["reason"]), ("no_changes", "Nothing to do."))
        self.assertEqual(self.github.pull_requests, [])

    def test_provider_failure_opens_no_pull_request_and_says_why(self):
        service, task_id = self.run_task(
            call("write_file", path="a.txt", content="a"),
            RuntimeError("provider is down"),
        )
        task = service.task(task_id)
        self.assertEqual(task["status"], "failed")
        self.assertIn("provider is down", task["reason"])
        self.assertEqual(self.github.pull_requests, [])

    def test_agent_that_never_finishes_is_stopped(self):
        service, task_id = self.run_task(*[call("read_file", path="greeting.txt")] * 101)
        self.assertEqual(service.task(task_id)["status"], "failed")
        self.assertIn("100 steps", service.task(task_id)["reason"])

    def test_event_log_survives_a_restart_of_the_service(self):
        service, task_id = self.run_task(say("Nothing to do."))
        restarted = self.service()
        self.assertEqual(restarted.events(task_id), service.events(task_id))
        self.assertEqual([e["type"] for e in restarted.events(task_id)], ["submitted", "reply", "finished"])


if __name__ == "__main__":
    unittest.main()
