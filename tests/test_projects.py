"""Projects and the Tasks started in them, through the web server."""
import unittest

from . import test_task_service as base
from . import test_web

ALICE, BOB, CAROL = (f"{n}@example.test" for n in ("alice", "bob", "carol"))


class ProjectTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    start, ask, introduce, submit, until = (getattr(test_web.WebTest, n) for n in ("start", "ask", "introduce", "submit", "until"))

    def serve(self, *replies):
        readable = (str(self.repo), "o/other")
        return self.start(*replies, repo_ok=lambda repo, person=None: repo in readable)

    def create(self, **body):
        status, made, _ = self.ask("POST", "/api/projects", {"goal": "Ship it", "repos": [str(self.repo)], **body}, user=ALICE)
        self.assertEqual(status, 201, made)
        return made["id"]

    def test_a_task_started_in_a_project_is_listed_there(self):
        self.serve(test_web.WRITE, base.say("done"))
        project = self.create()
        status, made, _ = self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "Greet", "project": project},
                                   user=ALICE)
        self.assertEqual(status, 201, made)
        task_id = made["id"]
        self.until(task_id, "pull_request_opened")
        status, shown, _ = self.ask("GET", f"/api/projects/{project}", user=ALICE)
        self.assertEqual((status, shown["mine"], shown["goal"]), (200, True, "Ship it"))
        self.assertEqual([(t["id"], t["project"]) for t in shown["tasks"]], [(task_id, project)])
        self.assertTrue(shown["tasks"][0]["pull_request"])
        self.assertIn("usd", shown)

    def test_the_owner_edits_and_archives_and_only_listed_repositories_are_used(self):
        self.serve(base.say("done"))
        project = self.create()
        path = f"/api/projects/{project}"
        refused = lambda **body: self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "x", "project": project, **body},
                                          user=ALICE)[0]
        for bad in ({"goal": " "}, {"repos": []}, {"repos": ["/etc"]}, {"archived": "yes"}):
            self.assertEqual(self.ask("POST", path, bad, user=ALICE)[0], 400, bad)
        self.assertEqual(refused(repo="o/other"), 400)
        self.assertEqual(refused(ask=True), 400)
        self.assertEqual(self.ask("POST", path, {"goal": "New goal", "repos": ["o/other"]}, user=ALICE)[0], 200)
        self.assertEqual(refused(), 400)
        self.assertEqual(self.ask("POST", path, {"repos": [str(self.repo)], "archived": True}, user=ALICE)[0], 200)
        self.assertEqual(refused(), 400)
        shown = self.ask("GET", path, user=ALICE)[1]
        self.assertEqual((shown["goal"], shown["repos"], shown["archived"], shown["tasks"]), ("New goal", [str(self.repo)], True, []))

    def test_an_invited_person_watches_and_a_stranger_sees_nothing(self):
        self.serve(base.say("done"))
        project = self.create()
        path = f"/api/projects/{project}"
        self.assertEqual(self.ask("GET", path, user=CAROL)[0], 404)
        self.assertEqual(self.ask("GET", "/api/projects", user=CAROL)[1], [])
        self.assertEqual(self.ask("POST", path, {"goal": "mine now"}, user=CAROL)[0], 404)
        shown = self.ask("GET", path, user=BOB)[1]
        self.assertEqual((shown["mine"], "usd" in shown), (False, False))
        self.assertEqual([p["id"] for p in self.ask("GET", "/api/projects", user=BOB)[1]], [project])
        self.assertEqual(self.ask("POST", path, {"goal": "mine now"}, user=BOB)[0], 403)
        self.assertEqual(self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "x", "project": project}, user=BOB)[0], 400)
