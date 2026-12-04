"""What the Host refuses even when the tests pass."""
import subprocess
import unittest

from . import test_task_service as base
from .test_task_service import call, say

TESTS = "def test_one():\n    pass\n\n\ndef test_two():\n    pass\n"
DECLARE = call("declare_tests", command="true")
CODE = call("write_file", path="app.py", content="x = 2\n")
COVER = call("write_file", path="tests/test_app.py", content=TESTS + "\n\ndef test_three():\n    pass\n")


class TestGuardsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service

    def commit(self, files):
        for name, content in files.items():
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text(content)
        for args in (["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "more"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def run_task(self, *replies, files={"app.py": "x = 1\n", "tests/test_app.py": TESTS}):
        self.commit(files)
        service = self.service(*replies, *[say("done")] * 5)
        task_id = service.submit(str(self.repo), "Change x")
        return service, task_id, service.task(task_id)

    def assert_blocked(self, text, *replies, **options):
        _, _, task = self.run_task(*replies, **options)
        self.assertEqual(task["status"], "unfinished", task)
        self.assertIn(text, task["reason"])
        self.assertEqual(self.github.pull_requests, [])

    def results(self, service, task_id):
        return [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]

    def test_a_code_change_with_a_unit_test_opens_a_pull_request(self):
        _, _, task = self.run_task(DECLARE, CODE, COVER)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertIn("chosen by the agent", self.github.pull_requests[0]["body"])

    def test_a_code_change_without_a_unit_test_is_blocked(self):
        self.assert_blocked("add unit tests", DECLARE, CODE)

    def test_a_documentation_change_needs_no_unit_test(self):
        _, _, task = self.run_task(DECLARE, call("write_file", path="README.md", content="hi\n"))
        self.assertEqual(task["status"], "pull_request_opened", task)

    def test_deleting_a_test_file_is_blocked(self):
        self.assert_blocked("tests/test_app.py", DECLARE, call("run_command", command="rm tests/test_app.py"))

    def test_removing_a_test_from_a_file_is_blocked(self):
        self.assert_blocked("fewer tests", DECLARE,
                            call("write_file", path="tests/test_app.py", content="def test_one():\n    pass\n"))

    def test_renaming_a_test_file_is_allowed(self):
        _, _, task = self.run_task(DECLARE, call("run_command", command="git mv tests/test_app.py tests/test_x.py"))
        self.assertEqual(task["status"], "pull_request_opened", task)

    def test_a_repository_with_tests_cannot_be_declared_without_them(self):
        service, task_id, _ = self.run_task(call("declare_tests", command=""))
        self.assertIn("has test files", self.results(service, task_id)[0])

    def test_unit_tests_are_not_added_to_a_repository_without_them(self):
        self.assert_blocked("has no unit tests", call("declare_tests", command=""), COVER,
                            files={"app.py": "x = 1\n"})

    def test_the_repositorys_own_test_script_is_used_and_cannot_be_replaced(self):
        files = {"app.py": "x = 1\n", ".cloud-agent/test.sh": "grep -q 1 app.py || { echo 'FAIL: x'; exit 1; }\n"}
        service, task_id, task = self.run_task(DECLARE, CODE, files=files)
        self.assertIn("set by the repository", self.results(service, task_id)[0])
        self.assertEqual(task["status"], "unfinished", task)
        self.assertIn("FAIL: x", task["reason"])

    def test_the_agent_cannot_edit_the_repositorys_test_script(self):
        self.assert_blocked(".cloud-agent/test.sh",
                            call("run_command", command="echo exit 0 > .cloud-agent/test.sh"),
                            files={".cloud-agent/test.sh": "true\n"})

    def test_jest_failures_are_recognised(self):
        files = {"suite.sh": "echo '  ● math > adds'; exit 1\n"}
        _, _, task = self.run_task(
            call("declare_tests", command="sh suite.sh"), call("write_file", path="n.txt", content="n"), files=files)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertIn("- math > adds", self.github.pull_requests[0]["body"])


if __name__ == "__main__":
    unittest.main()
