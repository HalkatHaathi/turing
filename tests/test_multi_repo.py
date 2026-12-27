"""A Task with a primary repository and attached ones: one folder each, one pull request per repository changed."""
import subprocess
import threading
import unittest

from cloud_agent.fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .test_task_service import call, say


def declare(repo):
    return call("declare_tests", command="", repo=repo)


class MultiRepoTest(unittest.TestCase):
    service = base.TaskServiceTest.service

    def setUp(self):
        base.TaskServiceTest.setUp(self)
        self.lib = self.tmp / "lib"
        self.lib.mkdir()
        (self.lib / "lib.txt").write_text("lib\n")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "init"]):
            subprocess.run(["git", *args], cwd=self.lib, check=True)

    def submit(self, *replies, attach=None):
        service = self.service(*replies)
        return service, service.submit(str(self.repo), "Greet", attach=[str(self.lib)] if attach is None else attach)

    def test_each_repository_changed_gets_its_own_pull_request(self):
        service, task_id = self.submit(
            declare("repo"), declare("lib"),
            call("write_file", path="repo/greeting.txt", content="hello world\n"),
            call("write_file", path="lib/lib.txt", content="lib 2\n"), say("done"))
        task = service.task(task_id)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual({pr["repo"] for pr in self.github.pull_requests}, {str(self.repo), str(self.lib)})
        by_repo = {pr["repo"]: pr for pr in self.github.pull_requests}
        self.assertIn("+hello world", by_repo[str(self.repo)]["patch"])
        self.assertIn("+lib 2", by_repo[str(self.lib)]["patch"])
        self.assertEqual(task["pull_request"], by_repo[str(self.repo)]["url"])
        self.assertEqual({p["repo"] for p in task["pull_requests"]}, {str(self.repo), str(self.lib)})
        self.assertEqual((task["added"], task["removed"]), (2, 2))

    def test_a_repository_the_agent_left_alone_gets_no_pull_request(self):
        service, task_id = self.submit(declare("repo"), declare("lib"),
                                       call("write_file", path="lib/lib.txt", content="lib 2\n"), say("done"))
        self.assertEqual([pr["repo"] for pr in self.github.pull_requests], [str(self.lib)])
        task = service.task(task_id)
        self.assertEqual(task["pull_request"], None)
        self.assertEqual(len(task["pull_requests"]), 1)

    def test_tests_are_declared_and_measured_for_each_repository(self):
        service, task_id = self.submit(
            call("declare_tests", command="true", repo="repo"), declare("lib"),
            call("write_file", path="repo/greeting.txt", content="hello world\n"), say("done"))
        body = self.github.pull_requests[0]["body"]
        self.assertIn("`true` passed", body)
        self.assertEqual([e["repo"] for e in service.events(task_id) if e["type"] == "baseline"], [str(self.repo)])

    def test_writing_in_a_repository_whose_tests_are_not_declared_is_refused(self):
        service, task_id = self.submit(declare("repo"),
                                       call("write_file", path="lib/lib.txt", content="x\n"), say("done"))
        self.assertTrue(any("declare_tests" in out for out in
                            [e["output"] for e in service.events(task_id) if e["type"] == "tool_result"]))

    def test_the_same_repository_twice_or_two_with_one_name_is_refused(self):
        service = self.service()
        with self.assertRaisesRegex(ValueError, "twice"):
            service.submit(str(self.repo), "Greet", attach=[str(self.repo)])
        other = self.tmp / "elsewhere" / "lib"
        other.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "same name"):
            service.submit(str(self.repo), "Greet", attach=[str(self.lib), str(other)])

    def test_at_most_five_repositories(self):
        service = self.service()
        with self.assertRaisesRegex(ValueError, "at most 5"):
            service.submit(str(self.repo), "Greet", attach=[f"o/r{i}" for i in range(5)])

    def test_a_repository_the_token_cannot_read_is_refused_before_anything_starts(self):
        self.github.refused = {str(self.lib)}
        service = self.service()
        with self.assertRaisesRegex(ValueError, "cannot read.*lib"):
            service.submit(str(self.repo), "Greet", attach=[str(self.lib)])
        self.assertEqual(service.tasks(), [])

    def both(self, *then):
        return (declare("repo"), declare("lib"), call("write_file", path="repo/greeting.txt", content="hello world\n"),
                call("write_file", path="lib/lib.txt", content="lib 2\n"), say("done"), *then)

    def test_a_pull_request_that_fails_for_a_reason_the_code_can_fix_goes_back_to_the_agent(self):
        self.github.refuse_open[str(self.lib)] = [RuntimeError("git push failed: pre-receive hook declined")]
        service, task_id = self.submit(*self.both(call("write_file", path="lib/lib.txt", content="lib 3\n"),
                                                  say("fixed")))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        by_repo = {pr["repo"]: pr for pr in self.github.pull_requests}
        self.assertEqual(len(self.github.pull_requests), 2)
        self.assertIn("+lib 3", by_repo[str(self.lib)]["patch"])
        told = [e["text"] for e in service.events(task_id) if e["type"] == "feedback"]
        self.assertTrue(any("pre-receive" in text and "lib" in text for text in told), told)

    def test_a_failure_no_code_change_can_fix_pauses_the_task_for_a_person(self):
        self.github.refuse_open[str(self.lib)] = [RuntimeError("GitHub answered 403: Resource not accessible")]
        service, task_id = self.submit(*self.both(say("never asked")))
        task = service.task(task_id)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("403", task["reason"])

    def test_the_agent_gets_five_rounds_per_repository_and_then_the_task_is_unfinished(self):
        self.github.refuse_open[str(self.lib)] = [RuntimeError("git push failed: pre-receive hook declined")] * 9
        service, task_id = self.submit(*self.both(*[say("again")] * 8))
        task = service.task(task_id)
        self.assertEqual(task["status"], "unfinished", task)
        self.assertIn("pre-receive", task["reason"])

    def test_pull_requests_link_to_each_other_once_there_are_two(self):
        service, task_id = self.submit(*self.both())
        by_repo = {pr["repo"]: pr for pr in self.github.pull_requests}
        self.assertIn("Related pull requests", by_repo[str(self.repo)]["body"])
        self.assertIn(by_repo[str(self.lib)]["url"], by_repo[str(self.repo)]["body"])
        self.assertIn(by_repo[str(self.repo)]["url"], by_repo[str(self.lib)]["body"])

    def test_one_pull_request_has_nothing_to_link_to(self):
        self.submit(declare("repo"), declare("lib"), call("write_file", path="lib/lib.txt", content="x\n"), say("done"))
        self.assertNotIn("Related", self.github.pull_requests[0]["body"])


class MultiRepoWebTest(MultiRepoTest):
    ask, introduce = test_web.WebTest.ask, test_web.WebTest.introduce
    both = MultiRepoTest.both

    def serve(self, service):
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda r, person=None: True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.introduce()

    def test_attached_repositories_must_be_names_of_one_owner_and_at_most_five_in_all(self):
        service = self.service()
        self.serve(service)
        send = lambda attach: self.ask("POST", "/api/tasks", {"repo": "o/main", "request": "x", "attach": attach})[0]
        self.assertEqual(send(["other/lib"]), 400)  # another owner
        self.assertEqual(send(["../etc"]), 400)
        self.assertEqual(send("lib"), 400)
        self.assertEqual(send([f"r{i}" for i in range(5)]), 400)
        self.assertEqual(send(["main"]), 400)  # twice

    def test_the_changes_of_each_repository_are_served_apart(self):
        service = self.service(*self.both())
        task_id = service.submit(str(self.repo), "Greet", attach=[str(self.lib)], creator="alice@example.test")
        self.serve(service)
        status, body, _ = self.ask("GET", f"/api/tasks/{task_id}/changes")
        self.assertEqual(status, 200)
        self.assertEqual([r["repo"] for r in body["repos"]], [str(self.repo), str(self.lib)])
        self.assertIn("+lib 2", body["repos"][1]["patch"])
        self.assertIn("+hello world", body["patch"])

    def test_a_schedule_keeps_its_attached_repositories(self):
        service = self.service()
        self.serve(service)
        made = self.ask("POST", "/api/automations", {"name": "n", "repo": "o/main", "request": "r", "every": "day",
                                                     "attach": ["lib", "o/docs"]})
        self.assertEqual(made[0], 201, made)
        [mine] = self.ask("GET", "/api/automations")[1]
        self.assertEqual(mine["attach"], ["o/lib", "o/docs"])
        bad = self.ask("POST", "/api/automations", {"name": "n", "repo": "o/main", "request": "r", "every": "day",
                                                    "attach": ["x/lib"]})
        self.assertEqual(bad[0], 400)


if __name__ == "__main__":
    unittest.main()


class MultiRepoTrackTest(unittest.TestCase):
    service = base.TaskServiceTest.service
    setUp = MultiRepoTest.setUp

    def edit(self, repo, text):
        path = "repo/greeting.txt" if repo == "repo" else "lib/lib.txt"
        return (declare("repo"), declare("lib"), call("write_file", path=path, content=text), say("done"))

    def track(self, *replies):
        """A Project over both repositories whose first Task changes only the primary one."""
        service = self.service(*replies)
        repos = [str(self.repo), str(self.lib)]
        project = service.projects.add("me", "Ship it", repos)
        first = service.submit(repos[0], "Greet", attach=repos[1:], creator="me", project=project)
        self.assertEqual(service.task(first)["status"], "pull_request_opened", service.task(first))
        second = service.submit(repos[0], "More", attach=repos[1:], creator="me", project=project,
                                track=service.task(first)["track"])
        return service, project, first, second

    def shown(self, repo, branch, path):
        there = self.github._remotes.get(str(repo), str(repo))  # a branch already there is committed to in place
        return subprocess.run(["git", "show", f"{branch}:{path}"], cwd=there, capture_output=True,
                              check=True).stdout.decode()

    def test_a_later_task_commits_to_the_tracks_branch_and_drafts_one_in_an_untouched_repository(self):
        service, project, first, second = self.track(
            *self.edit("repo", "one\n"), declare("repo"), declare("lib"),
            call("write_file", path="repo/extra.txt", content="two\n"),
            call("write_file", path="lib/lib.txt", content="lib 2\n"), say("done"))
        task = service.task(second)
        self.assertEqual(task["status"], "pull_request_opened", task)
        by_repo = {pr["repo"]: pr for pr in self.github.pull_requests}
        self.assertEqual(len(self.github.pull_requests), 2)
        self.assertEqual((by_repo[str(self.repo)]["branch"], by_repo[str(self.lib)]["branch"]),
                         (f"agent/{first}", f"agent/{second}"))
        self.assertEqual([p["draft"] for p in self.github.pull_requests], [True, True])
        self.assertEqual(self.shown(self.repo, f"agent/{first}", "greeting.txt"), "one\n")
        self.assertEqual(self.shown(self.repo, f"agent/{first}", "extra.txt"), "two\n")
        urls = service.ready_track(project, "me", task["track"])
        self.assertEqual(sorted(urls), sorted(pr["url"] for pr in self.github.pull_requests))
        self.assertEqual([p["draft"] for p in self.github.pull_requests], [False, False])

    def test_a_commit_that_fails_in_one_repository_does_not_lose_the_others(self):
        def refuse(*args, **named):
            raise RuntimeError("GitHub answered 403: protected branch")

        def then():  # the second Task is about to work: the Track's branch turns out to be protected
            self.github.commit_to = refuse
            return declare("repo")

        service, _, _, second = self.track(
            *self.edit("repo", "one\n"), then, declare("lib"),
            call("write_file", path="lib/lib.txt", content="lib 2\n"),
            call("write_file", path="repo/extra.txt", content="two\n"), say("done"))
        task = service.task(second)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("403", task["reason"])
        saved = [e["repo"] for e in service.events(second) if e["type"] == "changes"]
        self.assertEqual(set(saved), {str(self.repo), str(self.lib)})

    def test_committing_to_a_branch_takes_attached_repositories_that_have_it(self):
        for repo in (self.repo, self.lib):
            subprocess.run(["git", "branch", "feature"], cwd=repo, check=True)
        service = self.service(declare("repo"), declare("lib"),
                               call("write_file", path="lib/lib.txt", content="lib 2\n"), say("done"))
        task_id = service.submit(str(self.repo), "Greet", attach=[str(self.lib)], from_branch="feature", direct=True)
        task = service.task(task_id)
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual(self.github.pull_requests, [])
        self.assertEqual(self.shown(self.lib, "feature", "lib.txt"), "lib 2\n")
