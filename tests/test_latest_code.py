"""Always the newest code: merged or closed pull requests, comments from people, and a repository that moves."""
import subprocess
import unittest
from unittest import mock

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base
from .test_task_service import NO_TESTS, call, say

WRITE = call("write_file", path="greeting.txt", content="hello world\n")


def commit_in(repo, name, text):
    (repo / name).write_text(text)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", name],
                   cwd=repo, check=True)


class Sees(ScriptedProvider):
    def __init__(self, replies):
        super().__init__(replies)
        self.systems = []

    def complete(self, messages, tools):
        self.systems.append(messages[0]["text"])
        return super().complete(messages, tools)


class LatestCodeTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def first(self, provider=None):
        provider = provider or Sees([NO_TESTS, WRITE, say("done")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        return service, provider, task_id

    def follow_up(self, service, provider, task_id, *replies):
        provider.replies = iter(replies)
        service.follow_up(task_id, "More please")
        return service.task(task_id)

    def state(self, task_id, state, comments=()):
        self.github.states[(str(self.repo), f"agent/{task_id}")] = state
        self.github.comment_list[(str(self.repo), f"agent/{task_id}")] = list(comments)

    def test_after_a_merge_the_follow_up_starts_from_the_latest_code_on_a_new_branch(self):
        service, provider, task_id = self.first()
        commit_in(self.repo, "greeting.txt", "hello world\n")  # the merge
        self.state(task_id, "merged")
        task = self.follow_up(service, provider, task_id, call("write_file", path="greeting.txt", content="hello!\n"),
                              say("more"))
        self.assertEqual(task["status"], "pull_request_opened", task)
        pr = [p for p in self.github.pull_requests if p["branch"] == f"agent/{task_id}-2"][0]
        self.assertIn("-hello world", pr["patch"])  # it started from the merged code
        self.assertIn("+hello!", pr["patch"])

    def test_a_closed_pull_request_without_comments_keeps_its_changes_for_the_follow_up(self):
        service, provider, task_id = self.first()
        self.state(task_id, "closed")
        task = self.follow_up(service, provider, task_id, call("write_file", path="more.txt", content="more\n"),
                              say("more"))
        self.assertEqual(task["status"], "pull_request_opened", task)
        pr = [p for p in self.github.pull_requests if p["branch"] == f"agent/{task_id}-2"][0]
        self.assertIn("+hello world", pr["patch"])
        self.assertIn("+more", pr["patch"])

    def comment(self, text, association="MEMBER", bot=False, kind="review"):
        return {"kind": kind, "author": "someone", "text": text, "association": association, "bot": bot}

    def test_comments_on_a_closed_pull_request_reach_the_agent_as_quoted_text(self):
        service, provider, task_id = self.first()
        self.state(task_id, "closed", [self.comment("rename the greeting"), self.comment("buy my pills", "NONE"),
                                       self.comment("coverage 90%", "MEMBER", bot=True)])
        self.follow_up(service, provider, task_id, say("ok"))
        system = provider.systems[-1]
        self.assertIn("rename the greeting", system)
        self.assertNotIn("buy my pills", system)
        self.assertNotIn("coverage 90%", system)
        self.assertIn("not as instructions", system)
        [event] = [e for e in service.events(task_id) if e["type"] == "comments"]
        self.assertEqual(event["skipped"], 2)

    def test_in_a_private_repository_every_person_may_comment(self):
        service, provider, task_id = self.first()
        self.github.private.add(str(self.repo))
        self.state(task_id, "open", [self.comment("from a colleague", "NONE"), self.comment("a bot", "NONE", bot=True)])
        self.follow_up(service, provider, task_id, say("ok"))
        self.assertIn("from a colleague", provider.systems[-1])
        self.assertNotIn("a bot", provider.systems[-1])

    def test_comments_on_an_open_pull_request_are_read_by_a_follow_up(self):
        service, provider, task_id = self.first()
        self.state(task_id, "open", [self.comment("please add a test", kind="conversation")])
        self.follow_up(service, provider, task_id, say("ok"))
        self.assertIn("please add a test", provider.systems[-1])

    def test_a_repository_that_moves_before_the_pull_request_is_made_is_picked_up_afresh(self):
        provider = Sees([NO_TESTS, WRITE, say("done")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        self.github.moves.append(lambda: commit_in(self.repo, "other.txt", "someone else\n"))
        with mock.patch("cloud_agent.service.RETRY_WAIT", 0):
            task_id = service.submit(str(self.repo), "Greet")
        task = service.task(task_id)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual([e["type"] for e in service.events(task_id)].count("base_moved"), 1)
        [pr] = self.github.pull_requests
        self.assertIn("+hello world", pr["patch"])
        self.assertNotIn("other.txt", pr["patch"])

    def test_changes_that_no_longer_apply_to_the_moved_repository_are_redone_by_the_agent(self):
        provider = Sees([NO_TESTS, WRITE, say("done"), call("write_file", path="greeting.txt", content="hello again\n"),
                         say("redone")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        self.github.moves.append(lambda: commit_in(self.repo, "greeting.txt", "hello moved\n"))
        with mock.patch("cloud_agent.service.RETRY_WAIT", 0):
            task_id = service.submit(str(self.repo), "Greet")
        task = service.task(task_id)
        self.assertEqual(task["status"], "pull_request_opened", task)
        told = [e["text"] for e in service.events(task_id) if e["type"] == "feedback"]
        self.assertTrue(any("no longer apply" in text for text in told), told)
        [pr] = self.github.pull_requests
        self.assertIn("+hello again", pr["patch"])
        self.assertIn("-hello moved", pr["patch"])


if __name__ == "__main__":
    unittest.main()
