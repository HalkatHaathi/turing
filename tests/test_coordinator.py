"""The Coordinator: a conversation about a Project that reads its repositories and Tasks and changes nothing."""
import subprocess
import time
import unittest

from cloud_agent.github import GitHub

from . import test_projects as projects
from . import test_task_service as base
from . import test_web

ALICE, BOB, CAROL = (f"{n}@example.test" for n in ("alice", "bob", "carol"))


class Heard(base.ScriptedProvider):
    """Keeps what the model was given each time."""

    seen = []

    def complete(self, messages, tools):
        self.seen.append((messages, [t["name"] for t in tools]))
        return super().complete(messages, tools)


class CoordinatorTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask, introduce, until = (getattr(test_web.WebTest, n) for n in ("ask", "introduce", "until"))
    start, serve, create = test_web.WebTest.start, projects.ProjectTest.serve, projects.ProjectTest.create

    def answers(self, project, count, user=ALICE):
        deadline = time.monotonic() + 30
        while True:
            events = self.ask("GET", f"/api/projects/{project}/events", user=user)[1]
            if sum(e["type"] == "finished" for e in events) >= count:
                return events
            self.assertLess(time.monotonic(), deadline, events)
            time.sleep(0.1)

    def say(self, project, text, user=ALICE):
        return self.ask("POST", f"/api/projects/{project}/say", {"text": text}, user=user)[0]

    def test_it_reads_the_code_and_the_tasks_and_is_not_a_task(self):
        service = self.serve(test_web.WRITE, base.say("greeting changed"), base.call("read_file", path="greeting.txt"),
                             base.call("run_command", command="touch x"), base.say("It says hello."), base.say("Still so."))
        Heard.seen.clear()
        service.provider.__class__ = Heard
        project = self.create()
        status, made, _ = self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "Greet", "project": project},
                                   user=ALICE)
        self.assertEqual(status, 201, made)
        self.until(made["id"], "pull_request_opened")
        self.assertEqual(self.say(project, "What does the greeting say?"), 202)
        events = self.answers(project, 1)
        outputs = [e["output"] for e in events if e["type"] == "tool_result"]
        self.assertIn("hello", outputs[0])
        self.assertIn("not available", outputs[1])
        messages, tools = Heard.seen[-1]
        self.assertIn(made["id"], messages[0]["text"])  # it sees the Project's Tasks
        self.assertIn("greeting changed", messages[0]["text"])
        self.assertEqual(set(tools), {"read_file", "fetch_output", "search_context", "read_context", "list_files",
                                      "search_code", "propose_tasks"})
        self.assertEqual(self.say(project, "Sure?"), 202)
        self.answers(project, 2)
        self.assertEqual([t["id"] for t in self.ask("GET", "/api/tasks", user=ALICE)[1]], [made["id"]])
        self.assertEqual(self.ask("GET", f"/api/tasks/project-{project}", user=ALICE)[0], 404)
        self.assertEqual(self.ask("POST", f"/api/tasks/project-{project}/delete", {}, user=ALICE)[0], 404)

    def test_a_watcher_reads_the_conversation_and_cannot_write_in_it(self):
        self.serve(base.say("Hello."))
        project = self.create()
        self.assertEqual(self.say(project, "Hi"), 202)
        self.answers(project, 1, user=BOB)
        self.assertEqual(self.say(project, "Do as I say", user=BOB), 403)
        self.assertEqual(self.say(project, "Hi", user=CAROL), 404)
        self.assertEqual(self.ask("GET", f"/api/projects/{project}/events", user=CAROL)[0], 404)
        self.assertEqual(self.say(project, "  "), 400)

    def test_it_reads_several_repositories_each_in_its_own_folder(self):
        second = self.tmp / "api"
        second.mkdir()
        (second / "AGENTS.md").write_text("Be kind.\n")
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "i"]):
            subprocess.run(["git", *args], cwd=second, check=True)
        repos = (str(self.repo), str(second))
        service = self.start(base.call("read_file", path="api/AGENTS.md"), base.say("Kindness."),
                             repo_ok=lambda repo, person=None: repo in repos)
        project = self.create(repos=list(repos))
        self.assertEqual(self.say(project, "Rules?"), 202)
        events = self.answers(project, 1)
        self.assertEqual(events[-1]["status"], "answered", events[-1])
        self.assertIn("Be kind.", [e["output"] for e in events if e["type"] == "tool_result"][-1])


def quiet(service):
    """Wait until nothing is being written, so that the folder is not deleted under a Coordinator's turn."""
    before, deadline = None, time.monotonic() + 30
    while time.monotonic() < deadline:
        now = [len(service.log.read(t)) for t in service.log.tasks()]
        if now == before:
            return
        before = now
        time.sleep(1)


class Split(base.ScriptedProvider):
    """The Coordinator and the Tasks each read their own script, whichever of them runs first."""

    def __init__(self, coordinator, tasks):
        super().__init__(tasks)
        self.coordinator = iter(coordinator)

    def complete(self, messages, tools):
        if any(t["name"] == "propose_tasks" for t in tools):
            return next(self.coordinator, base.say("Noted."))
        return super().complete(messages, tools)


class ProposalTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service

    def propose(self, *tasks, after=()):
        service = self.service()
        service.provider = Split([base.call("propose_tasks", tasks=list(tasks)), base.say("Proposed.")], after)
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        service.say(project, "me", "Plan it")
        self.addCleanup(quiet, service)
        return service, project

    def until(self, service, task_id, *statuses):
        deadline = time.monotonic() + 30
        while service.task(task_id)["status"] not in statuses:
            self.assertLess(time.monotonic(), deadline, service.task(task_id))
            time.sleep(0.05)

    def test_nothing_starts_until_the_owner_approves_and_the_plan_can_be_changed(self):
        work = [base.NO_TESTS, base.say("nothing")] * 3
        service, project = self.propose({"brief": "API", "key": "a", "track": "t"}, {"brief": "UI", "needs": ["a"]},
                                        {"brief": "Docs", "track": "t"}, {"brief": "Extra"}, after=work)
        pending, _ = service.proposals(project)
        self.assertEqual(([i["id"] for i in pending], pending[1]["needs"], pending[1]["track"]),
                         (["p1", "p2", "p3", "p4"], ["p1"], "t"))
        self.assertEqual(service.tasks(), [])
        with self.assertRaises(ValueError):
            service.decide(project, "someone else", [{"id": "p1", "approve": True}])
        with self.assertRaises(ValueError):  # it needs p1
            service.decide(project, "me", [{"id": "p2", "approve": True}])
        started = service.decide(project, "me", [{"id": "p1", "approve": True, "brief": "API, edited"},
                                                 {"id": "p2", "approve": True}, {"id": "p3", "approve": True, "track": "new"},
                                                 {"id": "p4", "approve": False}])
        api, ui, docs = (service.task(started[k]) for k in ("p1", "p2", "p3"))
        self.assertEqual((api["request"], ui["needs"], ui["track"]), ("API, edited", [api["id"]], api["track"]))
        self.assertNotEqual(docs["track"], api["track"])
        self.assertEqual(service.proposals(project)[0], [])
        with self.assertRaises(ValueError):  # decided once
            service.decide(project, "me", [{"id": "p1", "approve": True}])
        for task_id in started.values():
            self.until(service, task_id, "no_changes")

    def test_declining_declines_what_needs_it_and_a_follow_up_waits_too(self):
        service, project = self.propose({"brief": "API", "key": "a"}, {"brief": "UI", "needs": ["a"]})
        self.assertEqual(service.decide(project, "me", [{"id": "p1", "approve": False}]), {})
        self.assertEqual(service.proposals(project)[0], [])
        self.assertEqual(service.tasks(), [])

    def test_a_follow_up_starts_only_once_approved(self):
        service = self.service(base.NO_TESTS, base.say("nothing"), lambda: self.follow(task_id), base.say("Proposed."),
                               base.say("done again"), base.say("Noted."))
        self.addCleanup(quiet, service)
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        task_id = service.submit(str(self.repo), "Do it", creator="me", project=project)
        service.say(project, "me", "More?")
        self.assertEqual(len([e for e in service.events(task_id) if e["type"] == "followup"]), 0)
        service.decide(project, "me", [{"id": "p1", "approve": True}])
        self.until(service, task_id, "no_changes")
        self.assertEqual([e["text"] for e in service.events(task_id) if e["type"] == "followup"], ["Also the docs"])

    def follow(self, task_id):
        return base.call("propose_tasks", tasks=[{"brief": "Also the docs", "follow_up": task_id}])

    def test_it_can_propose_marking_a_track_ready_and_only_the_owner_does_it(self):
        service = self.service()
        self.addCleanup(quiet, service)
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        service.provider = Split([], [base.NO_TESTS, base.call("run_command", command="echo x > x.txt"), base.say("done")])
        task_id = service.submit(str(self.repo), "Do it", creator="me", project=project)
        service.provider.coordinator = iter([base.call("propose_tasks", tasks=[
            {"brief": "It is all in", "ready": service.task(task_id)["track"]}]), base.say("Proposed.")])
        service.say(project, "me", "Done?")
        self.assertTrue(self.github.pull_requests[0]["draft"])
        service.decide(project, "me", [{"id": "p1", "approve": True}])
        self.assertFalse(self.github.pull_requests[0]["draft"])

    def test_a_wrong_proposal_is_told_so_and_none_of_it_is_kept(self):
        service, project = self.propose({"brief": "Fine"}, {"brief": "Bad", "needs": ["nope"]})
        [output] = [e["output"] for e in service.events(f"project-{project}") if e["type"] == "tool_result"]
        self.assertIn("error: task 2", output)
        self.assertEqual(service.proposals(project)[0], [])


class WakingTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service
    until = ProposalTest.until

    def turns(self, service, project, count):
        talk = f"project-{project}"
        deadline = time.monotonic() + 30
        while sum(e["type"] == "finished" for e in service.events(talk)) < count:
            self.assertLess(time.monotonic(), deadline, service.events(talk))
            time.sleep(0.05)
        return service.events(talk)

    def test_it_takes_a_turn_when_a_task_ends_and_hears_of_those_that_end_meanwhile_together(self):
        def meanwhile():  # two more Tasks end while the Coordinator is answering
            for task in ("b", "c"):
                service.log.append(task, "submitted", repo=str(self.repo), request=task, creator="me", provider=None,
                                   project=project)
                service._finish(task, "failed", reason="boom")
            return base.say("Heard of the first.")

        service = self.service(base.say("Hi."), base.NO_TESTS, base.say("nothing"), meanwhile, base.say("And two more."))
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        service.say(project, "me", "Hello")
        first = service.submit(str(self.repo), "Do it", creator="me", project=project)
        events = self.turns(service, project, 3)
        time.sleep(0.5)
        woken = [[n["task"] for n in e["news"]] for e in service.events(f"project-{project}") if e.get("news")]
        self.assertEqual(woken, [[first], ["b", "c"]])
        self.assertEqual([e["text"] for e in events if e["type"] == "reply"],
                         ["Hi.", "Heard of the first.", "And two more."])

    def test_a_coordinator_nobody_has_talked_to_stays_quiet(self):
        service = self.service(base.NO_TESTS, base.say("nothing"))
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        service.submit(str(self.repo), "Do it", creator="me", project=project)
        time.sleep(0.5)
        self.assertEqual(service.events(f"project-{project}"), [])


class FailureTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    service = base.TaskServiceTest.service
    until = ProposalTest.until

    def failed(self, *replies):
        """A Task that ended without a result, one that needs it, and one that needs that."""
        def stop():  # one of the endings without a result
            service.stop(service.tasks()[0]["id"])
            return base.NO_TESTS

        service = self.service(stop, *replies)
        project = service.projects.add("me", "Ship it", [str(self.repo)])
        a = service.submit(str(self.repo), "A", creator="me", project=project)
        b = service.submit(str(self.repo), "B", wait=False, creator="me", project=project, needs=[a])
        c = service.submit(str(self.repo), "C", wait=False, creator="me", project=project, needs=[b])
        self.assertEqual(service.task(a)["status"], "stopped")
        return service, project, a, b, c

    def test_retrying_runs_it_again_and_then_what_needs_it(self):
        service, _, a, b, c = self.failed(*[base.NO_TESTS, base.say("nothing")] * 3)
        time.sleep(0.3)
        self.assertEqual([service.task(t)["waiting"] for t in (b, c)], [True, True])
        service.retry(a, wait=False)
        for task_id in (a, b, c):
            self.until(service, task_id, "no_changes")

    def test_dropping_drops_all_that_depends_on_it_and_they_stay_listed(self):
        service, project, a, b, c = self.failed()
        service.drop(a)
        self.assertEqual([(service.task(t)["status"], service.task(t)["dropped"]) for t in (a, b, c)],
                         [("stopped", True)] * 3)
        self.assertEqual(len(service.project(project)["tasks"]), 3)
        with self.assertRaises(ValueError):
            service.retry(b)
        with self.assertRaises(ValueError):
            service.submit(str(self.repo), "D", creator="me", project=project, needs=[a])


class MarkReadyCallTest(unittest.TestCase):
    def test_a_draft_is_marked_over_graphql_and_a_refusal_is_said(self):
        github = GitHub({"me": "t"}).as_("me")
        sent, answer = [], {}
        pr = {"state": "open", "draft": True, "node_id": "N1", "html_url": "https://github.com/me/app/pull/1"}

        def api(method, path, credential, body=None):
            sent.append((method, path, body))
            return [pr] if method == "GET" else answer

        github._api = api
        self.assertEqual(github.mark_ready("me/app", "agent/x"), pr["html_url"])
        self.assertEqual((sent[-1][1], sent[-1][2]["variables"]), ("/graphql", {"id": "N1"}))
        answer["errors"] = [{"message": "not allowed"}]
        with self.assertRaisesRegex(ValueError, "not allowed"):
            github.mark_ready("me/app", "agent/x")
