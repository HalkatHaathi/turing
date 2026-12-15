"""Task outcome: what became of a Task's pull requests, found by asking GitHub now and then."""
import unittest

from cloud_agent import insights, loop
from cloud_agent.insights import Insights
from cloud_agent.service import PR_POLL, PR_WATCH

from . import test_task_service as base

OPENED = {"type": "pr_opened", "repo": "a/x", "pull_request": "u", "branch": "b"}


def merged(repo="a/x", human=0):
    return {"type": "pr_merged", "repo": repo, "human_commits": human}


class RuleTest(unittest.TestCase):
    def test_the_outcome_follows_what_became_of_the_pull_requests(self):
        other = {**OPENED, "repo": "a/y"}
        for events, want in (
                ([OPENED], "open"),
                ([OPENED, merged()], "merged_clean"),
                ([OPENED, merged(human=2)], "merged_edited"),
                ([OPENED, {"type": "pr_closed", "repo": "a/x"}], "closed"),
                ([OPENED, other, merged()], "open"),
                ([OPENED, other, merged(), merged("a/y")], "merged_clean"),
                ([OPENED, other, merged(), {"type": "pr_closed", "repo": "a/y"}], "merged_edited"),
                # a renewed pull request starts over
                ([OPENED, {"type": "pr_closed", "repo": "a/x"}, OPENED], "open"),
                ([{"type": "submitted", "repo": "a/x"}, {"type": "finished", "status": "pull_request_opened", "pull_request": "u"}], "open"),
                ([{"type": "submitted", "repo": "a/x"}, {"type": "finished", "status": "pull_request_opened", "pull_request": "u"},
                  merged()], "merged_clean"),
                ([{"type": "finished", "status": "failed"}], "failed"),
                ([{"type": "finished", "status": "no_changes"}], "no_changes"),
                ([{"type": "finished", "status": "answered"}], None), ([], None)):
            self.assertEqual(loop.task_outcome(events), want, events)


class PollTest(unittest.TestCase):
    setUp_repo, run_task, service = base.TaskServiceTest.setUp, base.TaskServiceTest.run_task, base.TaskServiceTest.service

    def setUp(self):
        self.setUp_repo()
        self.store = Insights()
        insights.use(self.store)
        self.addCleanup(insights.use, None)
        self.asked = []
        ask = self.github.pull_request_state
        self.github.pull_request_state = lambda repo, branch: (self.asked.append(branch), ask(repo, branch))[1]

    def opened(self):
        service = self.service(base.NO_TESTS, base.call("write_file", path="greeting.txt", content="hi\n"), base.say("Done."))
        task_id = service.submit(str(self.repo), "Greet", creator="ada")
        pr = self.github.pull_requests[-1]
        return service, task_id, (pr["repo"], pr["branch"])

    def outcome(self, service, task_id):
        return service.figures(task_id)["outcome"]

    def counted(self):
        return {r["outcome"]: r["calls"] for r in self.store.read(0, integration="task") if r["operation"] == "pr"}

    def test_an_open_pull_request_is_asked_about_every_ten_minutes_and_not_more_often(self):
        service, task_id, _ = self.opened()
        now = service.log.span(task_id)[1] + 1
        service.poll_pull_requests(now)
        service.poll_pull_requests(now + PR_POLL - 1)
        self.assertEqual(len(self.asked), 1)
        service.poll_pull_requests(now + PR_POLL)
        self.assertEqual((len(self.asked), self.outcome(service, task_id)), (2, "open"))

    def test_a_merge_is_recorded_once_with_the_commits_people_added_and_counted_without_the_person(self):
        service, task_id, key = self.opened()
        self.github.states[key], self.github.human_commits[key] = "merged", 1
        service.poll_pull_requests(service.log.span(task_id)[1] + 1)
        service.poll_pull_requests(service.log.span(task_id)[1] + 10_000)
        self.assertEqual(len(self.asked), 1)  # no longer watched
        [merge] = [e for e in service.events(task_id) if e["type"] == "pr_merged"]
        self.assertEqual(merge["human_commits"], 1)
        self.assertEqual((self.outcome(service, task_id), self.counted()), ("merged_edited", {"merged_edited": 1}))
        self.assertEqual({r["who"] for r in self.store.read(0, integration="task")}, {self.store.person_id("ada")})

    def test_a_merge_with_only_the_agents_commits_is_clean_and_a_close_is_a_close(self):
        service, task_id, key = self.opened()
        self.github.states[key] = "merged"
        service.poll_pull_requests(service.log.span(task_id)[1] + 1)
        self.assertEqual(self.outcome(service, task_id), "merged_clean")
        service, task_id, key = self.opened()
        self.github.states[key] = "closed"
        service.poll_pull_requests(service.log.span(task_id)[1] + 1)
        self.assertEqual((self.outcome(service, task_id), self.counted()), ("closed", {"merged_clean": 1, "closed": 1}))

    def test_one_that_stays_open_is_asked_hourly_after_two_days_and_dropped_after_a_month(self):
        service, task_id, _ = self.opened()
        start = service.log.span(task_id)[1]
        service.poll_pull_requests(start + 3 * 86400)
        service.poll_pull_requests(start + 3 * 86400 + 3000)
        self.assertEqual(len(self.asked), 1)
        service.poll_pull_requests(start + 3 * 86400 + 3600)
        self.assertEqual(len(self.asked), 2)
        service.poll_pull_requests(start + PR_WATCH + 86400)
        self.assertEqual((len(self.asked), service.log.watched()), (2, []))

    def test_a_failed_ask_is_tried_again_next_time_and_a_deleted_task_is_not_asked_about(self):
        service, task_id, key = self.opened()
        now = service.log.span(task_id)[1] + 1
        self.github.pull_request_state = lambda *a: 1 / 0  # GitHub is away
        service.poll_pull_requests(now)
        self.assertEqual(self.outcome(service, task_id), "open")
        service.log.delete(task_id)
        self.assertEqual(service.log.watched(), [])

    def test_a_task_that_fails_has_the_failed_outcome(self):
        self.github.refuse_open[str(self.repo)] = [RuntimeError("refused")]
        service, task_id = self.run_task(base.call("write_file", path="greeting.txt", content="hi\n"), base.say("Done."))
        self.assertEqual((service.task(task_id)["status"], self.outcome(service, task_id)), ("failed", "failed"))
