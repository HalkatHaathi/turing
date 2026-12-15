"""Starting a Task from a branch, and seeing where the agent's branch stands among the others."""
import subprocess
import unittest

from . import test_task_service as base


class BranchesTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service

    def git(self, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args], cwd=self.repo,
                              check=True, capture_output=True, text=True).stdout.strip()

    def feature_branch(self):
        default = self.git("rev-parse", "--abbrev-ref", "HEAD")
        self.git("checkout", "-qb", "feature")
        (self.repo / "feature.txt").write_text("from the branch\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "feature work")
        self.git("checkout", "-q", default)
        return default

    def test_a_task_started_from_a_branch_builds_on_it_and_asks_to_merge_into_it(self):
        self.feature_branch()
        service = self.service(base.NO_TESTS, base.call("read_file", path="feature.txt"),
                               base.call("write_file", path="more.txt", content="more\n"), base.say("done"))
        task_id = service.submit(str(self.repo), "Add more", from_branch="feature")
        task = service.task(task_id)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual((task["from_branch"], task["branch"]), ("feature", f"agent/{task_id}"))
        [pr] = self.github.pull_requests
        self.assertEqual(pr["base"], "feature")
        self.assertIn("more.txt", pr["patch"])
        self.assertNotIn("feature.txt", pr["patch"])  # only the new work

    def edit(self, name, text):
        return (base.NO_TESTS, base.call("write_file", path=name, content=text), base.say("done"))

    def test_a_task_can_commit_straight_to_the_chosen_branch_and_follow_up_there(self):
        self.feature_branch()
        before = self.git("rev-parse", "feature")
        service = self.service(*self.edit("more.txt", "more\n"), *self.edit("again.txt", "again\n"))
        task_id = service.submit(str(self.repo), "Add more", from_branch="feature", direct=True)
        task = service.task(task_id)
        self.assertEqual((task["status"], task["branch"], task["direct"]), ("pull_request_opened", "feature", True), task)
        self.assertEqual(self.git("rev-parse", "feature^"), before)  # added on top, nothing rewritten
        self.assertEqual(self.git("show", "feature:more.txt"), "more")
        self.assertEqual(self.github.pull_requests, [])
        service.follow_up(task_id, "Add again")
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual(self.git("show", "feature:again.txt"), "again")
        self.assertEqual(self.git("rev-list", "--count", f"{before}..feature"), "2")

    def test_what_someone_else_pushes_meanwhile_is_kept_and_the_work_is_redone_on_top(self):
        default = self.feature_branch()

        def colleague():
            self.git("checkout", "-q", "feature")
            (self.repo / "theirs.txt").write_text("theirs\n")
            self.git("add", "-A")
            self.git("commit", "-qm", "colleague")
            self.git("checkout", "-q", default)

        service = self.service(*self.edit("more.txt", "more\n"), base.say("done"), base.say("done"))
        self.github.moves = [lambda: None, colleague]  # the first look is submit checking that the branch exists
        task_id = service.submit(str(self.repo), "Add more", from_branch="feature", direct=True)
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual(self.git("show", "feature:theirs.txt"), "theirs")
        self.assertEqual(self.git("show", "feature:more.txt"), "more")

    def test_a_refused_commit_can_still_become_a_pull_request_into_the_branch(self):
        self.feature_branch()
        before = self.git("rev-parse", "feature")
        service = self.service(*self.edit("more.txt", "more\n"))

        def protected(*args, **named):
            raise RuntimeError("protected branch")
        self.github.commit_to = protected
        task_id = service.submit(str(self.repo), "Add more", from_branch="feature", direct=True)
        task = service.task(task_id)
        self.assertEqual((task["status"], task["draft_available"]), ("failed", True), task)
        service.open_draft(task_id)
        [pr] = self.github.pull_requests
        self.assertEqual((pr["branch"], pr["base"]), (f"agent/{task_id}", "feature"))
        self.assertEqual(self.git("rev-parse", "feature"), before)

    def test_committing_directly_needs_a_branch_that_is_not_the_default(self):
        default = self.feature_branch()
        service = self.service()
        for named in ({}, {"from_branch": default}, {"from_branch": "feature", "attach": ["other"]}):
            with self.assertRaises(ValueError):
                service.submit(str(self.repo), "Add more", direct=True, **named)
        self.assertEqual(service.tasks(), [])

    def test_the_real_servers_github_passes_on_every_call_the_service_makes(self):
        from cloud_agent.__main__ import _GitHubs
        from cloud_agent.fakes import RecordingGitHub
        public = {n for n, v in vars(RecordingGitHub).items() if callable(v) and not n.startswith("_")}
        self.assertEqual(public - set(vars(_GitHubs)), set())

    def test_a_branch_that_is_not_there_is_refused_before_anything_starts(self):
        service = self.service()
        for name in ("missing", "-x", "a..b"):
            with self.assertRaises(ValueError):
                service.submit(str(self.repo), "Add more", from_branch=name)
        self.assertEqual(service.tasks(), [])

    def test_the_branch_graph_shows_the_agents_branch_beside_the_default_one(self):
        default = self.feature_branch()
        service = self.service(base.NO_TESTS, base.call("write_file", path="more.txt", content="more\n"),
                               base.say("done"))
        task_id = service.submit(str(self.repo), "Add more")
        [graph] = service.branch_graph(task_id)
        self.assertEqual((graph["default"], graph["working"], graph["pushed"]), (default, f"agent/{task_id}", True))
        refs = {ref for line in graph["lines"] for ref in line["refs"]}
        self.assertLessEqual({default, f"agent/{task_id}"}, refs)
        here = [line for line in graph["lines"] if line["sha"] and graph["at"].startswith(line["sha"])]
        self.assertEqual(len(here), 1)  # the commit the work started from


if __name__ == "__main__":
    unittest.main()
