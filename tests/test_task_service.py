import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from cloud_agent.fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from cloud_agent.service import TaskService


def call(name, **input):
    return {"text": "", "tool_calls": [{"id": name, "name": name, "input": input}]}


# most tests are not about testing rules: they start by saying the repository has no tests
NO_TESTS = call("declare_tests", command="")


def say(text):
    return {"text": text, "tool_calls": []}


class TaskServiceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(TaskService.close_live)  # runs first: the live service still uses the directory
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
        service = self.service(NO_TESTS, *replies)
        task_id = service.submit(str(self.repo), "Greet the world")
        return service, task_id

    def outputs(self, service, task_id):
        results = [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]
        return results[1:]  # without the answer to NO_TESTS

    def test_task_opens_a_pull_request_with_the_agents_changes(self):
        service, task_id = self.run_task(
            call("write_file", path="greeting.txt", content="hello world\n"),
            say("Changed the greeting."),
        )
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened")
        [pr] = self.github.pull_requests
        self.assertIn("+hello world", pr["patch"])
        self.assertTrue(pr["body"].startswith("Changed the greeting."), pr["body"])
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

    def test_other_names_for_an_argument_are_turned_into_the_ones_the_tool_expects(self):
        service, task_id = self.run_task(
            call("write_file", file_path="a.txt", contents="a\n"),
            call("run_command", cmd="cat a.txt", description="look"),
            say("done"),
        )
        self.assertEqual(self.outputs(service, task_id), ["written", "exit code 0\na\n"])
        sent = [c["input"] for e in service.events(task_id) if e["type"] == "reply" for c in e["tool_calls"]]
        self.assertEqual(sent[1:], [{"path": "a.txt", "content": "a\n"}, {"command": "cat a.txt"}],
                         "the history the model sees uses the tool's own names")

    def test_arguments_that_cannot_be_matched_are_explained_and_nothing_runs(self):
        service, task_id = self.run_task(
            call("run_command", description="rm greeting.txt"),
            call("write_file", file="a.txt", filename="b.txt", content="x"),
            say("nothing to do"),
        )
        first, second = self.outputs(service, task_id)
        self.assertEqual(first, "error: run_command expects the arguments command; you sent description")
        self.assertIn("expects the arguments path, content", second)
        self.assertEqual(service.task(task_id)["status"], "no_changes", service.task(task_id))

    def test_no_changes_opens_no_pull_request_and_says_why(self):
        service, task_id = self.run_task(say("Nothing to do."))
        task = service.task(task_id)
        self.assertEqual((task["status"], task["reason"]), ("no_changes", "Nothing to do."))
        self.assertEqual(self.github.pull_requests, [])

    def test_provider_failure_opens_no_pull_request_and_says_why(self):
        service, task_id = self.run_task(
            call("write_file", path="a.txt", content="a"),
            *[RuntimeError("provider is down")] * 3,
        )
        task = service.task(task_id)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("provider is down", task["reason"])
        self.assertEqual(self.github.pull_requests, [])

    def test_git_warnings_are_not_mistaken_for_changes(self):
        self.run_task(
            call("run_command", command="echo '*.txt eol=lf' > .git/info/attributes && "
                 "printf 'hello\\r\\n' > greeting.txt"),
            say("done"),
        )
        self.assertEqual(self.github.pull_requests, [])

    def test_line_endings_survive_a_read_and_write(self):
        service, task_id = self.run_task(
            call("run_command", command="printf 'a\\r\\nb\\r\\n' > crlf.dat"),
            call("read_file", path="crlf.dat"),
            say("done"),
        )
        self.assertEqual(self.outputs(service, task_id)[1], "a\r\nb\r\n")

    def test_long_output_says_it_was_cut(self):
        service, task_id = self.run_task(
            call("write_file", path="big.txt", content="x" * 25_000),
            call("read_file", path="big.txt"),
            say("done"),
        )
        self.assertTrue(self.outputs(service, task_id)[1].endswith("[cut: 5000 more characters not shown]"))

    def test_a_background_process_does_not_stall_a_command(self):
        started = time.monotonic()
        service, task_id = self.run_task(call("run_command", command="sleep 5 & echo hi"), say("done"))
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual(self.outputs(service, task_id), ["exit code 0\nhi\n"])

    def test_silent_agent_still_gets_a_reason(self):
        service, task_id = self.run_task(say(""))
        self.assertEqual(service.task(task_id)["reason"], "the agent made no changes")

    def test_unknown_task_is_an_error(self):
        with self.assertRaises(KeyError):
            self.service().task("nope")

    def test_changes_are_kept_in_the_event_log(self):
        service, task_id = self.run_task(call("write_file", path="a.txt", content="kept\n"), say("done"))
        [changes] = [e for e in self.service().events(task_id) if e["type"] == "changes"]
        self.assertIn("+kept", changes["patch"])

    def commit_setup_script(self, script):
        (self.repo / ".cloud-agent").mkdir()
        (self.repo / ".cloud-agent" / "setup.sh").write_text(script)
        for args in (["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "setup"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def test_setup_script_runs_first_and_its_output_stays_out_of_the_pull_request(self):
        self.commit_setup_script("echo ready > installed.txt\n")
        service, task_id = self.run_task(
            call("read_file", path="installed.txt"),
            call("write_file", path="a.txt", content="a\n"),
            say("done"),
        )
        self.assertEqual(self.outputs(service, task_id)[0], "ready\n")
        self.assertNotIn("installed.txt", self.github.pull_requests[0]["patch"])

    def test_failing_setup_script_stops_the_task_and_says_why(self):
        self.commit_setup_script("echo no such package; exit 7\n")
        service, task_id = self.run_task(say("done"))
        task = service.task(task_id)
        self.assertEqual(task["status"], "failed")
        self.assertIn("exit code 7", task["reason"])
        self.assertIn("no such package", task["reason"])

    def test_editing_a_file_the_setup_script_made_fails_clearly(self):
        self.commit_setup_script("echo a=1 > local.cfg\n")
        service, task_id = self.run_task(call("run_command", command="echo b=2 >> local.cfg"), say("done"))
        task = service.task(task_id)
        self.assertEqual(task["status"], "failed")
        self.assertIn("local.cfg", task["reason"])
        self.assertEqual(self.github.pull_requests, [])

    def test_event_log_survives_a_restart_of_the_service(self):
        service, task_id = self.run_task(say("Nothing to do."))
        restarted = self.service()
        self.assertEqual(restarted.events(task_id), service.events(task_id))
        self.assertEqual([e["type"] for e in restarted.events(task_id)], ["submitted", "attempt", "sandbox_ready", "reply", "tool_started", "no_tests", "tool_result",
                          "reply", "verification", "finished"])


if __name__ == "__main__":
    unittest.main()
