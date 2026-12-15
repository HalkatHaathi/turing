"""Context items a person typed reach the Tasks of that repository: indexed in the background, searched once per request."""
import threading
import unittest

from cloud_agent import context, loop
from cloud_agent.context import Context, passages, sparse
from cloud_agent.fakes import HashEmbedder, LocalSandbox, MemoryIndex, ScriptedProvider
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web

PASSWORD = "The staging database password rotates every Monday. Fetch the new one from the vault."
LUNCH = "Lunch on Fridays is pizza from the place next door. Order before eleven."


class Seeing(ScriptedProvider):
    def __init__(self, replies):
        super().__init__(replies)
        self.seen = []

    def complete(self, messages, tools):
        self.seen.append(messages)
        return super().complete(messages, tools)


class Broken(HashEmbedder):
    def embed(self, texts):
        raise RuntimeError("the model is not installed")


class ContextItemsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies, window=None, embedder=None):
        self.index = MemoryIndex()
        self.context = Context(self.tmp / "events.db", embedder or HashEmbedder(), self.index)
        self.provider = Seeing([base.NO_TESTS, *replies])
        if window:
            self.provider.window = window
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github,
                                   context=self.context)

    def add(self, text, title="Notes", repo=None):
        item = self.context.add(repo or str(self.repo), title, text, "alice@example.test")
        self.context.wait()
        return item

    def submit(self, request="When does the staging database password rotate?"):
        return self.service.submit(str(self.repo), request)

    def system(self):
        return self.provider.seen[-1][0]["text"]

    def contexts(self, task_id):
        return [e for e in self.service.events(task_id) if e["type"] == "context"]

    def test_an_item_is_indexed_in_the_background_and_a_failure_says_why(self):
        self.start(base.say("done"))
        self.add(PASSWORD)
        self.assertEqual([i["state"] for i in self.context.items(str(self.repo))], ["ready"])
        self.context.embedder = Broken()
        self.add("another", "Second")
        second = self.context.items(str(self.repo))[1]
        self.assertEqual(second["state"], "failed")
        self.assertIn("the model is not installed", second["reason"])

    def test_the_matching_passage_reaches_the_agent_with_its_source(self):
        self.start(base.say("done"))
        self.add(PASSWORD, "Staging notes")
        self.add(LUNCH, "Office")
        task_id = self.submit()
        self.assertIn("rotates every Monday", self.system())
        self.assertIn("## From Staging notes", self.system())
        self.assertIn("reference text", self.system())
        [found] = self.contexts(task_id)
        self.assertEqual(found["items"], 2)

    def test_items_of_another_repository_never_appear(self):
        self.start(base.say("done"))
        self.add(PASSWORD, repo="someone/else")
        task_id = self.submit()
        self.assertNotIn("rotates every Monday", self.system())
        self.assertEqual(self.contexts(task_id), [])

    def test_a_task_that_is_resumed_does_not_search_again(self):
        self.start(loop.NeedsPerson("no balance"))
        self.add(PASSWORD)
        task_id = self.submit()
        self.assertEqual(self.service.task(task_id)["status"], "paused")
        self.provider.replies = iter([base.say("done")])
        self.service.resume(task_id)
        self.assertEqual(self.index.searches, 1)
        self.assertEqual(len(self.contexts(task_id)), 1)
        self.assertIn("rotates every Monday", self.system())

    def test_a_follow_up_searches_for_what_it_asks(self):
        self.start(base.call("write_file", path="greeting.txt", content="hi\n"), base.say("done"), base.say("again"))
        self.add(PASSWORD)
        self.add(LUNCH, "Office")
        task_id = self.submit()
        self.service.follow_up(task_id, "Friday pizza")
        self.assertEqual(self.index.searches, 2)
        self.assertIn("pizza", self.system())
        self.assertLess(self.system().index("pizza"), self.system().index("rotates every Monday"))  # best first

    def test_a_task_goes_on_when_search_is_down_and_says_why(self):
        self.start(base.say("done"))
        self.add(PASSWORD)
        self.index.broken = "Qdrant is not reachable"
        task_id = self.submit()
        self.assertNotEqual(self.service.task(task_id)["status"], "failed")
        [found] = self.contexts(task_id)
        self.assertIn("Qdrant is not reachable", found["unavailable"])
        self.assertEqual(found["passages"], [])

    def test_items_still_being_indexed_are_counted_not_waited_for(self):
        self.start(base.say("done"), embedder=Broken())
        self.add(PASSWORD)  # fails, so it is never ready
        [found] = self.contexts(self.submit())
        self.assertEqual((found["items"], found["unready"], found["passages"]), (0, 1, []))

    def test_the_passages_take_at_most_five_percent_of_the_window_and_8000_tokens(self):
        text = "\n\n".join(f"Section {n}. " + "staging password rotation detail " * 50 for n in range(60))
        for window, cap in ((8_000, 8_000 * 0.05 * 4), (1_000_000, 8_000 * 4)):
            self.setUp()
            self.start(base.say("done"), window=window)
            self.add(text[:100_000])
            [found] = self.contexts(self.submit())
            used = sum(len(p["text"]) for p in found["passages"])
            self.assertTrue(0 < used <= cap, (window, used))

    def test_an_item_left_unfinished_by_a_stopped_host_is_indexed_when_it_starts_again(self):
        self.start(base.say("done"))
        item = self.add(PASSWORD)
        self.context._execute("UPDATE items SET state = 'indexing' WHERE id = ?", (item,))
        again = Context(self.tmp / "events.db", HashEmbedder(), self.index)
        again.wait()
        self.assertEqual(again.items(str(self.repo))[0]["state"], "ready")

    def test_text_is_cut_into_passages_and_words_are_found_exactly(self):
        text = "\n\n".join(f"Paragraph {n}. " + "word " * 120 for n in range(12))
        pieces = passages(text)
        self.assertGreater(len(pieces), 2)
        self.assertTrue(all(len(p) <= context.PASSAGE + context.OVERLAP + 2 for p in pieces))
        self.assertTrue(all(f"Paragraph {n}." in "".join(pieces) for n in range(12)))
        self.assertEqual(sparse("Error E1234 E1234")["values"].count(2.0), 1)


class ContextWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def test_only_people_with_an_identity_add_and_list_items(self):
        index = MemoryIndex()
        store = Context(self.tmp / "events.db", HashEmbedder(), index)
        service = TaskService(self.tmp / "events.db", ScriptedProvider([]), LocalSandbox, self.github, context=store)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: repo == "me/app")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        body = {"repo": "me/app", "title": "Rules", "text": PASSWORD}
        self.assertEqual(self.ask("POST", "/api/context", body, user=None)[0], 401)
        self.assertEqual(self.ask("POST", "/api/context", {**body, "repo": "x"})[0], 400)
        self.assertEqual(self.ask("POST", "/api/context", {**body, "text": " "})[0], 400)
        status, items, _ = self.ask("POST", "/api/context", body)
        self.assertEqual((status, items[0]["added_by"]), (201, "alice@example.test"))
        store.wait()
        listed = self.ask("GET", "/api/context?repo=me/app", user="bob@example.test")[1]
        self.assertEqual([(i["title"], i["state"]) for i in listed], [("Rules", "ready")])
        self.assertNotIn("text", listed[0])


if __name__ == "__main__":
    unittest.main()
