"""Review mode: edits are summarised as they happen, and the person can undo them without stalling the agent."""
import unittest

from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService

from . import test_steering as steering
from . import test_task_service as base

SEES_HELLO = base.call("declare_tests", command="grep -q hello greeting.txt")
WRITE = base.call("write_file", path="greeting.txt", content="goodbye\n")


class ReviewTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    until = steering.SteeringTest.until

    def start(self, replies, at, review=True):
        provider = steering.Gated(replies, at=at)
        self.addCleanup(provider.release.set)
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        return service, service.submit(str(self.repo), "Greet", wait=False, review=review), provider

    def changes(self, service, task_id):
        return [e for e in service.events(task_id) if e["type"] == "change"]

    def test_each_edit_is_summarised_without_stopping_the_agent(self):
        service, task_id, _ = self.start([base.NO_TESTS, WRITE, base.call("run_command", command="echo x > new.txt"),
                                          base.say("done")], at=99)
        self.until(service, task_id, "pull_request_opened")
        first, second = self.changes(service, task_id)
        self.assertEqual(first["files"], [{"path": "greeting.txt", "status": "modified", "added": 1, "removed": 1,
                                           "by": "write_file"}])
        self.assertEqual(second["files"], [{"path": "new.txt", "status": "added", "added": 1, "removed": 0,
                                            "by": "command"}])

    def test_without_review_mode_there_are_no_summaries(self):
        service, task_id, _ = self.start([base.NO_TESTS, WRITE, base.say("done")], at=99, review=False)
        self.until(service, task_id, "pull_request_opened")
        self.assertEqual(self.changes(service, task_id), [])
        self.assertEqual(service.task(task_id)["mode"], "auto")

    def test_rejecting_reverts_the_file_reruns_the_tests_and_tells_the_agent(self):
        service, task_id, provider = self.start([SEES_HELLO, WRITE, base.say("done"), base.say("Reverted, fine.")], at=2)
        self.assertTrue(provider.entered.wait(30))
        service.review(task_id, "greeting.txt", "reject")
        with self.assertRaises(ValueError):
            service.review(task_id, "greeting.txt", "accept")  # already rejected
        provider.release.set()
        self.until(service, task_id, "no_changes")
        [reverted] = [e for e in service.events(task_id) if e["type"] == "reverted"]
        self.assertEqual((reverted["path"], reverted["exit_code"]), ("greeting.txt", 0))
        told = [m["text"] for m in provider.seen[-1] if m["role"] == "user"][-1]
        self.assertIn("rejected your change to greeting.txt", told)
        self.assertIn("exit code 0", told)
        self.assertEqual(self.github.pull_requests, [])

    def test_a_file_a_command_made_can_be_reverted_too(self):
        service, task_id, provider = self.start(
            [base.NO_TESTS, base.call("run_command", command="echo x > new.txt"), base.say("done"), base.say("ok")], at=2)
        self.assertTrue(provider.entered.wait(30))
        service.review(task_id, "new.txt", "reject")
        provider.release.set()
        self.until(service, task_id, "no_changes")
        [reverted] = [e for e in service.events(task_id) if e["type"] == "reverted"]
        self.assertNotIn("exit_code", reverted)  # the repository has no tests to run
        self.assertIn("no tests", [m["text"] for m in provider.seen[-1] if m["role"] == "user"][-1])

    def test_only_listed_files_of_a_working_task_can_be_reviewed(self):
        service, task_id, provider = self.start([base.NO_TESTS, WRITE, base.say("done")], at=2)
        self.assertTrue(provider.entered.wait(30))
        for path, decision in (("other.txt", "reject"), ("greeting.txt", "maybe")):
            with self.assertRaises(ValueError):
                service.review(task_id, path, decision)
        provider.release.set()
        self.until(service, task_id, "pull_request_opened")
        with self.assertRaises(ValueError):
            service.review(task_id, "greeting.txt", "accept")

    def test_edits_nobody_accepted_stay_and_are_listed_in_the_pull_request(self):
        edits = [base.NO_TESTS, base.call("write_file", path="a.txt", content="a\n"),
                 base.call("write_file", path="b.txt", content="b\n"), base.say("done")]
        service, task_id, provider = self.start(edits, at=3)
        self.assertTrue(provider.entered.wait(30))
        service.review(task_id, "a.txt", "accept")
        provider.release.set()
        self.until(service, task_id, "pull_request_opened")
        [pr] = self.github.pull_requests
        self.assertIn("a.txt", pr["patch"])
        self.assertIn("b.txt", pr["patch"])
        self.assertIn("## Not reviewed\n- b.txt (+1 −0)", pr["body"])
        self.assertNotIn("- a.txt", pr["body"])

    def test_the_mode_can_switch_while_the_task_works(self):
        service, task_id, provider = self.start(
            [base.NO_TESTS, base.call("write_file", path="a.txt", content="a\n"),
             base.call("write_file", path="b.txt", content="b\n"), base.say("done")], at=2, review=False)
        self.assertTrue(provider.entered.wait(30))
        service.set_mode(task_id, "review")
        self.assertEqual(service.task(task_id)["mode"], "review")
        provider.release.set()
        self.until(service, task_id, "pull_request_opened")
        self.assertEqual([c["files"][0]["path"] for c in self.changes(service, task_id)], ["b.txt"])
        with self.assertRaises(ValueError):
            service.set_mode(task_id, "review")  # at rest now


if __name__ == "__main__":
    unittest.main()
