"""The web app: signed-in people, submitting Tasks and watching their steps."""
import http.client
import json
import re
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base

WRITE = base.call("write_file", path="greeting.txt", content="hello world\n")


class WebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies, repo_ok=lambda repo, person=None: True):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, *replies]),
                              LocalSandbox, self.github)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=repo_ok)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(lambda: time.sleep(0.3))  # the Task has ended before the service closes
        self.introduce()
        return service

    def introduce(self, *users):
        """These people are Teammates who have invited each other, so each may watch the other's Tasks."""
        users = users or ("alice@example.test", "bob@example.test")
        people = self.server.people
        people.bootstrap.update(users)
        for user in users:
            people.admit(user, [user])
        for inviter in users:
            for other in users:
                if other != inviter:
                    people.invite(inviter, other)

    def ask(self, method, path, body=None, user="alice@example.test", **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        sent = {"Cookie": f"session={self.server.sessions.start(user)}", **headers} if user else dict(headers)
        if body is not None:
            sent.setdefault("Content-Type", "application/json")
        connection.request(method, path, json.dumps(body) if body is not None else None, sent)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, (json.loads(data) if response.getheader("Content-Type", "").startswith(
            "application/json") else data.decode()), response

    def submit(self, user="alice@example.test"):
        status, answer, _ = self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "Greet"}, user)
        self.assertEqual(status, 201, answer)
        return answer["id"]

    def until(self, task_id, *statuses):
        deadline = time.monotonic() + 30
        while True:
            status, task, _ = self.ask("GET", f"/api/tasks/{task_id}")
            if task["status"] in statuses:
                return task
            self.assertLess(time.monotonic(), deadline, task)
            time.sleep(0.1)

    def test_nobody_gets_in_without_signing_in(self):
        self.start()
        for method, path in (("GET", "/api/tasks"), ("POST", "/api/tasks")):
            self.assertEqual(self.ask(method, path, {} if method == "POST" else None, user=None)[0], 401, path)
        status, _, response = self.ask("GET", "/", user=None)
        self.assertEqual((status, response.getheader("Location")), (302, "/auth/signin"))

    def test_a_submitted_task_is_run_and_its_steps_can_be_watched(self):
        self.start(WRITE, base.say("Changed the greeting."))
        task_id = self.submit()
        task = self.until(task_id, "pull_request_opened")
        self.assertEqual(task["creator"], "alice@example.test")
        _, events, _ = self.ask("GET", f"/api/tasks/{task_id}/events?after=0")
        self.assertEqual(events[0]["type"], "submitted")
        self.assertIn("reply", [e["type"] for e in events])
        _, later, _ = self.ask("GET", f"/api/tasks/{task_id}/events?after={len(events) - 1}")
        self.assertEqual([e["type"] for e in later], ["finished"])
        self.assertFalse(any("patch" in e for e in events))  # whole patches are not streamed
        _, listed, _ = self.ask("GET", "/api/tasks")
        self.assertEqual([t["id"] for t in listed], [task_id])

    def test_a_teammate_can_watch_but_only_the_creator_can_control(self):
        self.start(WRITE, base.say("Done."), base.say("More."))
        task_id = self.submit()
        self.until(task_id, "pull_request_opened")
        bob = "bob@example.test"
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}", user=bob)[0], 200)
        for action, body in (("follow-up", {"message": "more"}), ("resume", {}), ("stop", {}),
                             ("message", {"text": "hi"})):
            self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/{action}", body, user=bob)[0], 403)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/follow-up", {"message": "more"})[0], 202)
        self.until(task_id, "no_changes")

    def test_the_creator_can_stop_and_message_only_a_task_at_work(self):
        self.start(WRITE, base.say("Done."))
        task_id = self.submit()
        self.until(task_id, "pull_request_opened")
        for action, body in (("stop", {}), ("message", {"text": "hi"})):
            self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/{action}", body)[0], 409)

    def providers(self, *replies):
        from cloud_agent.providers import ProviderStore
        from cloud_agent.loop import NeedsPerson
        made = []

        def make(format, model, key, base_url):
            made.append(key)
            return ScriptedProvider([NeedsPerson("the Provider answered 401")] if key == "bad"
                                    else [base.NO_TESTS, *replies])
        store = ProviderStore(self.tmp / "events.db", make=make)
        service = TaskService(self.tmp / "events.db", None, LocalSandbox, self.github, providers=store)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(lambda: time.sleep(0.3))
        self.introduce()
        return made

    def add_provider(self, name, key, user="alice@example.test"):
        return self.ask("POST", "/api/providers", {"name": name, "format": "anthropic", "model": "m", "key": key,
                                                   "base_url": ""}, user)

    def test_people_add_their_own_providers_and_keys_are_never_shown(self):
        self.providers()
        status, listed, _ = self.add_provider("mine", "secret-key-1")
        self.assertEqual(status, 201)
        self.assertNotIn("secret-key-1", json.dumps(listed))
        self.assertEqual([p["name"] for p in self.ask("GET", "/api/providers")[1]], ["mine"])
        self.assertEqual(self.ask("GET", "/api/providers", user="bob@example.test")[1], [])
        self.assertEqual(self.ask("POST", "/api/providers", {"name": "x"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/providers/mine/remove", {}, "bob@example.test")[0], 200)
        self.assertEqual(len(self.ask("GET", "/api/providers")[1]), 1)  # bob removed none of alice's
        self.ask("POST", "/api/providers/mine/remove", {})
        self.assertEqual(self.ask("GET", "/api/providers")[1], [])

    def test_a_provider_is_edited_without_its_key_which_never_goes_somewhere_new(self):
        made = self.providers()
        self.add_provider("mine", "secret-key-1")
        edit = {"name": "mine", "format": "anthropic", "model": "m2", "key": "", "base_url": ""}
        status, listed, _ = self.ask("POST", "/api/providers", edit)
        self.assertEqual((status, listed[0]["model"], made[-1]), (201, "m2", "secret-key-1"))
        moved = {**edit, "base_url": "https://elsewhere.example"}
        self.assertEqual(self.ask("POST", "/api/providers", moved)[0], 400)
        self.assertEqual(self.ask("POST", "/api/providers", edit, "bob@example.test")[0], 400)

    def test_a_task_needs_one_of_the_creators_providers_and_a_paused_one_can_switch(self):
        self.providers(WRITE, base.say("Done."))
        self.add_provider("broken", "bad")
        self.add_provider("good", "good-key")
        sent = {"repo": str(self.repo), "request": "Greet"}
        self.assertEqual(self.ask("POST", "/api/tasks", sent)[0], 400)  # none chosen
        self.assertEqual(self.ask("POST", "/api/tasks", {**sent, "provider": "good"}, "bob@example.test")[0], 400)
        status, answer, _ = self.ask("POST", "/api/tasks", {**sent, "provider": "broken"})
        task_id = answer["id"]
        self.until(task_id, "paused")
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/switch-provider", {"name": "good"},
                                  "bob@example.test")[0], 403)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/switch-provider", {"name": "nope"})[0], 400)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/switch-provider", {"name": "good"})[0], 202)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/resume", {})[0], 202)
        self.assertEqual(self.until(task_id, "pull_request_opened")["provider"], "good")

    def test_only_the_creator_answers_a_risky_command_and_each_person_has_a_list(self):
        from cloud_agent.risky import RiskyList
        service = TaskService(self.tmp / "events.db",
                              ScriptedProvider([base.NO_TESTS, base.call("run_command", command="rm greeting.txt"),
                                                base.say("done")]),
                              LocalSandbox, self.github, risky=RiskyList(self.tmp / "events.db"))
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(lambda: time.sleep(0.3))
        self.introduce()
        task_id = self.submit()
        deadline = time.monotonic() + 30
        while not self.ask("GET", f"/api/tasks/{task_id}")[1]["pending_approval"]:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        bob = "bob@example.test"
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/approve", {"allow": True}, bob)[0], 403)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/approve", {"allow": True})[0], 202)
        self.until(task_id, "pull_request_opened")
        self.assertEqual(self.ask("POST", "/api/risky", {"patterns": ["\\bnpm\\b"]})[0], 200)
        self.assertEqual(self.ask("GET", "/api/risky")[1], ["\\bnpm\\b"])
        self.assertIn("\\brm\\b", self.ask("GET", "/api/risky", user=bob)[1])  # his own, still the defaults
        self.assertEqual(self.ask("POST", "/api/risky", {"patterns": ["("]})[0], 400)
        self.assertEqual(self.ask("POST", "/api/risky", {"patterns": "x"})[0], 400)

    def test_unknown_tasks_and_bad_requests_are_refused(self):
        self.start()
        self.assertEqual(self.ask("GET", "/api/tasks/nope")[0], 404)
        self.assertEqual(self.ask("POST", "/api/tasks", {"repo": "x"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/tasks", {"repo": "", "request": "x"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/tasks", "not an object")[0], 400)

    def test_only_github_repositories_are_accepted_by_default(self):
        self.start(repo_ok=lambda r, p=None: __import__("cloud_agent.web", fromlist=["x"]).is_github_repo(r))
        for repo in (str(self.repo), "../etc/passwd", "/etc", "a/b/c", "file:///etc"):
            status, _, _ = self.ask("POST", "/api/tasks", {"repo": repo, "request": "x"})
            self.assertEqual(status, 400, repo)

    def test_other_sites_cannot_make_a_browser_submit_for_the_person(self):
        self.start()
        sent = {"repo": str(self.repo), "request": "Greet"}
        self.assertEqual(self.ask("POST", "/api/tasks", sent, Origin="https://evil.example")[0], 403)
        self.assertEqual(self.ask("POST", "/api/tasks", sent, **{"Content-Type": "text/plain"})[0], 415)

    def test_review_mode_is_chosen_and_switched_over_the_api(self):
        self.start()
        status, task, _ = self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "Greet", "review": True})
        self.assertEqual(status, 201, task)
        self.assertEqual(self.ask("GET", f"/api/tasks/{task['id']}")[1]["mode"], "review")
        bob = "bob@example.test"
        for action, body in (("mode", {"mode": "auto"}), ("review", {"path": "a", "decision": "accept"})):
            self.assertEqual(self.ask("POST", f"/api/tasks/{task['id']}/{action}", body, user=bob)[0], 403)

    def test_a_deleted_task_waits_in_the_trash_until_its_creator_restores_it(self):
        self.start(base.say("Nothing to do."))
        task_id = self.submit()
        self.until(task_id, "no_changes")
        path = f"/api/tasks/{task_id}"
        self.assertEqual(self.ask("POST", f"{path}/delete", {}, user="bob@example.test")[0], 403)
        self.assertEqual(self.ask("POST", f"{path}/delete", {})[0], 202)
        self.assertTrue(self.ask("GET", path)[1]["deleted"])
        self.assertEqual(self.ask("POST", f"{path}/resume", {})[0], 409)
        self.assertEqual(self.ask("POST", f"{path}/restore", {})[0], 202)
        self.assertFalse(self.ask("GET", path)[1]["deleted"])

    def test_the_page_comes_with_protective_headers(self):
        self.start()
        status, page, response = self.ask("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
        self.assertEqual(response.getheader("X-Content-Type-Options"), "nosniff")
        script = re.search(r'/_next/static/[^"]+\.js', page).group(0)  # the page's own files are served
        status, body, response = self.ask("GET", script)
        self.assertEqual((status, response.getheader("Content-Type").split(";")[0]), (200, "text/javascript"))
        self.assertEqual(self.ask("GET", "/_next/nope.js")[0], 404)
        self.assertEqual(self.ask("GET", "/..%2Fservice.py")[0], 404)  # nothing outside the static folder
        self.assertEqual(self.ask("GET", "/_next/static/../../web.py")[0], 404)
        self.assertEqual(self.ask("GET", "/tasks/abc")[0], 200)  # the same page shows one Task


if __name__ == "__main__":
    unittest.main()
