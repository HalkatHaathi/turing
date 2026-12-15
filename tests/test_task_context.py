"""Context items for one Task, and Tasks over several repositories."""
import threading
import unittest

from cloud_agent import loop
from cloud_agent.context import Context, task_scope
from cloud_agent.fakes import HashEmbedder, LocalSandbox, MemoryIndex
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .test_context_items import Seeing

ALICE, BOB = "alice@example.test", "bob@example.test"
SECRET = "The launch codename is Blue Heron and the launch day is a Thursday."


class TaskContextTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies):
        self.index = MemoryIndex()
        self.context = Context(self.tmp / "events.db", HashEmbedder(), self.index)
        self.provider = Seeing([base.NO_TESTS, *replies])
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github, context=self.context)
        self.repo_name = str(self.repo)

    def passages(self, task_id):
        [event] = [e for e in self.service.events(task_id) if e["type"] == "context"]
        return event["passages"]

    def test_items_given_with_the_request_are_seen_by_that_task_only(self):
        self.start(base.say("done"), base.say("done"))
        mine = self.service.submit(self.repo_name, "When is the launch day?", creator=ALICE,
                                   items=[{"title": "Launch", "text": SECRET}])
        other = self.service.submit(self.repo_name, "When is the launch day?", creator=BOB)
        self.assertEqual([p["text"] for p in self.passages(mine)], [SECRET])
        self.assertFalse([e for e in self.service.events(other) if e["type"] == "context"])
        self.assertEqual(self.context.items(self.repo_name), [])  # not an item of the repository

    def test_the_context_use_says_what_each_kind_takes(self):
        self.start(base.say("done"))
        task = self.service.submit(self.repo_name, "When is the launch day?", creator=ALICE,
                                   items=[{"title": "Launch", "text": SECRET}])
        use = self.service.context_use(task)
        sizes = {p["key"]: p["tokens"] for p in use["parts"]}
        self.assertEqual(set(sizes), {"messages", "items", "notes", "tools", "system"})
        self.assertGreater(sizes["items"], 0)
        self.assertGreater(sizes["tools"], 0)
        self.assertGreater(use["window"], 0)

    def test_the_parts_add_up_to_what_the_provider_counted(self):
        counted = {**base.say("done"), "usage": {"input": 9_000, "output": 5}}
        self.start(counted)
        task = self.service.submit(self.repo_name, "When is the launch day?", creator=ALICE)
        total = sum(p["tokens"] for p in self.service.context_use(task)["parts"])
        self.assertAlmostEqual(total, 9_000, delta=9_000 * 0.02)  # nothing was added after that reply but the reply

    def test_a_refused_item_stops_the_task_from_starting(self):
        self.start()
        with self.assertRaises(ValueError):
            self.service.submit(self.repo_name, "Look", creator=ALICE, items=[{"text": "A=1", "name": ".env"}])
        self.assertEqual(self.service.tasks(), [])

    def test_only_the_creator_adds_items_to_a_task_and_the_agent_can_search_them_while_it_works(self):
        self.start(loop.NeedsPerson("no balance"))
        task_id = self.service.submit(self.repo_name, "Look", creator=ALICE)
        with self.assertRaises(PermissionError):
            self.service.add_task_context(task_id, "Launch", SECRET, BOB)
        self.service.add_task_context(task_id, "Launch", SECRET, ALICE)
        self.context.wait()
        view = self.service._context_of(task_id)
        self.assertEqual([p["text"] for p in view.search("launch day", [self.repo_name], 3)], [SECRET])
        self.assertEqual(view.read(1, [self.repo_name])[1], SECRET)
        self.assertEqual(self.context.search("launch day", [self.repo_name], 3), [])  # other Tasks: nothing

    def test_deleting_a_task_removes_its_items_files_and_vectors(self):
        self.start(base.say("done"))
        task_id = self.service.submit(self.repo_name, "Look", creator=ALICE, items=[{"text": SECRET}])
        self.context.wait()
        with self.assertRaises(PermissionError):
            self.service.delete_task(task_id, BOB)
        self.service.delete_task(task_id, ALICE)
        self.assertEqual(self.context.items(task_scope(task_id)), [])
        self.assertFalse(list(self.context.files.rglob("*.txt")))
        self.assertEqual(self.index.points, {})
        self.assertEqual(self.service.tasks(), [])

    def test_a_task_over_several_repositories_searches_the_items_of_all_of_them(self):
        self.start(base.say("done"))
        for name, text in (("me/app", "The app deploys with Argo on Fridays."), ("me/lib", "The lib publishes to PyPI on Mondays.")):
            self.context.add(name, name, text, ALICE)
        self.context.wait()
        view = self.service._context_of("t1")
        self.assertEqual({p["title"] for p in view.search("deploys publishes", ["me/app", "me/lib"], 5)}, {"me/app", "me/lib"})
        self.assertEqual({p["title"] for p in view.search("deploys publishes", ["me/app"], 5)}, {"me/app"})

    def test_changing_a_tasks_own_item_tells_only_that_task(self):
        self.start(loop.NeedsPerson("no balance"), loop.NeedsPerson("no balance"))
        first = self.service.submit(self.repo_name, "Look", creator=ALICE, items=[{"title": "Launch", "text": SECRET}])
        second = self.service.submit(self.repo_name, "Look", creator=ALICE)
        self.context.wait()
        [item] = [i["id"] for i in self.context.items(task_scope(first))]
        self.service.replace_context(item, "", SECRET + " Updated.", ALICE)
        told = lambda t: [e for e in self.service.events(t) if e["type"] == "context_outdated"]
        self.assertEqual((len(told(first)), len(told(second))), (1, 0))


class TaskContextWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask, introduce = test_web.WebTest.ask, test_web.WebTest.introduce

    def test_routes_check_who_is_asking(self):
        store = Context(self.tmp / "events.db", HashEmbedder(), MemoryIndex())
        service = TaskService(self.tmp / "events.db", Seeing([base.NO_TESTS, loop.NeedsPerson("x")]), LocalSandbox,
                              self.github, context=store)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.introduce(ALICE, BOB)
        status, made, _ = self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "Look",
                                                           "items": [{"text": SECRET, "name": "launch.md"}]}, ALICE)
        self.assertEqual(status, 201)
        task = made["id"]
        self.assertEqual(self.ask("POST", "/api/tasks", {"repo": str(self.repo), "request": "x",
                                                         "items": [{"text": "A=1", "name": ".env"}]}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task}/context", {"text": "more"}, BOB)[0], 403)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task}/context", {"text": "more"}, user=None)[0], 401)
        self.assertEqual(self.ask("POST", f"/api/tasks/{task}/context", {"text": "more"}, ALICE)[0], 201)
        self.assertEqual(len(self.ask("GET", f"/api/tasks/{task}/context", user=ALICE)[1]), 2)
        self.assertEqual(self.ask("GET", f"/api/tasks/{task}/context", user=BOB)[1], [])
        self.assertEqual(self.ask("GET", f"/api/context?repo=task:{task}", user=ALICE)[1], [])  # not reachable as a repository


if __name__ == "__main__":
    unittest.main()
