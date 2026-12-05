import subprocess
import unittest

from . import test_task_service as base
from .test_task_service import call, say

# a stand-in test suite: "greets" is the feature, "old" fails whenever the file `broken` exists
SUITE = """status=0
grep -q "^hello" greeting.txt || { echo "FAIL: greets"; status=1; }
[ -f broken ] && { echo "FAIL: old"; status=1; }
touch test-artifact
exit $status
"""
GOOD = call("write_file", path="greeting.txt", content="hello world\n")
BAD = call("write_file", path="greeting.txt", content="goodbye\n")
DECLARE = call("declare_tests", command="sh suite.sh")


class TestingRulesTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service

    def commit(self, **files):
        for name, content in files.items():
            (self.repo / name.replace("_sh", ".sh")).write_text(content)
        for args in (["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "more"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def run_task(self, *replies):
        service = self.service(*replies)
        return service, service.submit(str(self.repo), "Greet the world")

    def events(self, service, task_id, type):
        return [e for e in service.events(task_id) if e["type"] == type]

    def verdict(self, suite, *replies):
        self.commit(suite_sh=suite)
        service, task_id = self.run_task(DECLARE, *replies, *[say("done")] * 5)
        return service, task_id

    def test_only_a_test_that_failed_at_baseline_can_be_required(self):
        service, task_id = self.verdict(SUITE, call("require_passing", test="no_such_test"))
        self.assertIn("did not fail", self.events(service, task_id, "tool_result")[1]["output"])

    def test_parametrised_pytest_names_are_told_apart(self):
        suite = """echo "FAILED t.py::t[a one] - boom"
grep -q world greeting.txt && echo "FAILED t.py::t[a two] - boom"
exit 1
"""
        service, task_id = self.verdict(suite, GOOD)
        self.assertEqual(service.task(task_id)["status"], "unfinished")

    def test_a_go_package_that_stops_building_blocks(self):
        suite = """echo "--- FAIL: TestOld"
grep -q world greeting.txt && echo "FAIL pkg [build failed]"
exit 1
"""
        service, task_id = self.verdict(suite, GOOD)
        self.assertEqual(service.task(task_id)["status"], "unfinished")

    def test_a_run_that_was_cut_short_blocks(self):
        for suite in ('echo "FAIL: old"; exit 137\n', 'echo "FAILED a"; echo "!! stopping after 1 failures !!"; exit 1\n'):
            with self.subTest(suite):
                service, task_id = self.verdict(suite, GOOD)
                self.assertEqual(service.task(task_id)["status"], "unfinished")

    def test_files_written_by_a_check_test_stay_out_of_the_pull_request(self):
        check = call("write_check_test", path="check.sh", content="echo noise > check.log\n", command="sh check.sh")
        service, task_id = self.run_task(call("declare_tests", command=""), GOOD, check, say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertNotIn("check.log", self.github.pull_requests[0]["patch"])

    def test_a_check_test_cannot_be_turned_into_a_delivered_file_by_accident(self):
        check = call("write_check_test", path="check.sh", content="true\n", command="sh check.sh")
        service, task_id = self.run_task(
            call("declare_tests", command=""), check, call("write_file", path="./check.sh", content="x"), say("done"))
        self.assertIn("is a check test", self.events(service, task_id, "tool_result")[2]["output"])

    def test_a_check_test_cannot_take_the_place_of_a_deleted_file(self):
        service, task_id = self.run_task(
            call("declare_tests", command=""), call("run_command", command="rm greeting.txt"),
            call("write_check_test", path="greeting.txt", content="x", command="true"), say("done"))
        self.assertIn("already exists", self.events(service, task_id, "tool_result")[2]["output"])

    def test_a_failed_attempt_keeps_the_agents_latest_check_test(self):
        self.commit(suite_sh=SUITE)
        check = call("write_check_test", path="check.sh", content="true\n", command="sh check.sh")
        edit = call("run_command", command="echo '# edited' >> check.sh; chmod +x check.sh")
        look = call("run_command", command="tail -1 check.sh; test -x check.sh && echo executable")
        service, task_id = self.run_task(DECLARE, check, edit, BAD, say("done"), look, GOOD, say("done"))
        self.assertEqual(self.events(service, task_id, "tool_result")[4]["output"],
                         "exit code 0\n# edited\nexecutable\n")

    def test_deleting_every_file_does_not_lose_the_work(self):
        self.commit(suite_sh=SUITE)
        service, task_id = self.run_task(DECLARE, call("run_command", command="git rm -rqf ."), *[say("done")] * 5)
        self.assertEqual(service.task(task_id)["status"], "unfinished", service.task(task_id))

    def test_work_is_saved_when_the_provider_fails(self):
        service, task_id = self.run_task(call("declare_tests", command=""), GOOD, *[RuntimeError("down")] * 3)
        self.assertEqual(service.task(task_id)["status"], "paused")
        self.assertIn("+hello world", self.events(service, task_id, "changes")[0]["patch"])

    def test_fixing_one_of_two_old_failures_is_not_a_new_failure(self):
        # unittest closes with a count, "FAILED (failures=2)", which is not the name of a test
        suite = """n=0
grep -q world greeting.txt || { echo "FAIL: greets"; n=$((n+1)); }
echo "FAIL: old"; n=$((n+1))
echo "FAILED (failures=$n)"
exit 1
"""
        self.commit(suite_sh=suite)
        service, task_id = self.run_task(DECLARE, GOOD, say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual(self.events(service, task_id, "baseline")[0]["failing"], ["greets", "old"])

    def test_agent_iterates_until_the_tests_pass(self):
        self.commit(suite_sh=SUITE)
        service, task_id = self.run_task(DECLARE, BAD, say("done"), GOOD, say("Greets the world."))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual([e["passed"] for e in self.events(service, task_id, "verification")], [False, True])
        self.assertIn("FAIL: greets", self.events(service, task_id, "feedback")[0]["text"])
        [pr] = self.github.pull_requests
        self.assertIn("`sh suite.sh` passed", pr["body"])
        self.assertNotIn("test-artifact", pr["patch"])
        self.assertFalse(pr["draft"])

    def test_pre_existing_failures_are_listed_and_do_not_block(self):
        self.commit(suite_sh=SUITE, broken="")
        service, task_id = self.run_task(DECLARE, GOOD, say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("## Pre-existing failures\n- old", self.github.pull_requests[0]["body"])

    def test_a_feature_test_that_already_failed_must_still_pass(self):
        self.commit(suite_sh=SUITE, broken="")
        service, task_id = self.run_task(
            DECLARE, call("require_passing", test="old"), GOOD, *[say("done")] * 5)
        self.assertEqual(service.task(task_id)["status"], "unfinished")

    def test_work_that_cannot_pass_is_saved_explained_and_offered_as_a_draft(self):
        self.commit(suite_sh=SUITE)
        service, task_id = self.run_task(DECLARE, BAD, *[say("done")] * 5)
        task = service.task(task_id)
        self.assertEqual((task["status"], task["draft_available"]), ("unfinished", True))
        self.assertIn("FAIL: greets", task["reason"])
        self.assertEqual(self.github.pull_requests, [])
        url = service.open_draft(task_id)
        [pr] = self.github.pull_requests
        self.assertTrue(pr["draft"])
        self.assertIn("+goodbye", pr["patch"])
        self.assertIn("FAIL: greets", pr["body"])
        self.assertEqual(service.task(task_id)["pull_request"], url)
        with self.assertRaises(ValueError):
            service.open_draft(task_id)

    def test_failures_that_cannot_be_told_apart_block(self):
        self.commit(suite_sh="echo boom; exit 1\n")
        service, task_id = self.run_task(DECLARE, GOOD, *[say("done")] * 5)
        self.assertEqual(service.task(task_id)["status"], "unfinished")

    def test_files_cannot_be_written_before_the_tests_are_declared(self):
        service, task_id = self.run_task(GOOD, say("done"))
        [result] = self.events(service, task_id, "tool_result")
        self.assertIn("declare_tests", result["output"])
        self.assertEqual(service.task(task_id)["status"], "no_changes")

    def test_tests_cannot_be_declared_after_changing_files(self):
        self.commit(suite_sh=SUITE)
        service, task_id = self.run_task(
            call("run_command", command="echo world > greeting.txt"), DECLARE, *[say("done")] * 5)
        self.assertIn("before changing", self.events(service, task_id, "tool_result")[1]["output"])
        self.assertEqual(service.task(task_id)["status"], "unfinished")

    def test_check_tests_must_pass_and_never_reach_the_pull_request(self):
        self.commit(suite_sh=SUITE)
        check = call("write_check_test", path="check.sh", content="grep -q world greeting.txt\n",
                     command="sh check.sh")
        service, task_id = self.run_task(DECLARE, check, say("done"), GOOD, say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("sh check.sh", self.events(service, task_id, "feedback")[0]["text"])
        self.assertNotIn("check.sh", self.github.pull_requests[0]["patch"])
        self.assertIn("`sh check.sh`", self.github.pull_requests[0]["body"])

    def test_a_check_test_cannot_replace_an_existing_file(self):
        service, task_id = self.run_task(
            call("declare_tests", command=""),
            call("write_check_test", path="greeting.txt", content="x", command="true"), say("done"))
        self.assertIn("already exists", self.events(service, task_id, "tool_result")[1]["output"])

    def test_without_tests_the_pull_request_says_what_was_verified(self):
        service, task_id = self.run_task(
            call("declare_tests", command=""), GOOD, say(""), say("Read the file back."))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertIn("no tests", self.github.pull_requests[0]["body"])
        self.assertIn("Read the file back.", self.github.pull_requests[0]["body"])


if __name__ == "__main__":
    unittest.main()
