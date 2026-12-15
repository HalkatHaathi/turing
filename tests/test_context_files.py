"""Files as Context items: who may change them, replacing without a gap, secrets kept out, Tasks told, the index rebuilt."""
import hashlib
import sqlite3
import threading
import unittest
from contextlib import closing

from cloud_agent import loop
from cloud_agent.context import Context, MAX_BYTES
from cloud_agent.fakes import HashEmbedder, LocalSandbox, MemoryIndex
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .test_context_items import Broken, Seeing

ALICE, BOB, BOSS = "alice@example.test", "bob@example.test", "boss@example.test"
OLD = "The staging database password rotates every Monday. Fetch the new one from the vault."
NEW = "The staging database password now rotates every Friday. Ask platform for the token."


class Counting(HashEmbedder):
    calls = 0

    def embed(self, texts):
        self.calls += len(texts)
        return super().embed(texts)


class ContextFilesTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies, embedder=None):
        self.index = MemoryIndex()
        self.embedder = embedder or Counting()
        self.context = Context(self.tmp / "events.db", self.embedder, self.index, owner=BOSS)
        self.provider = Seeing([base.NO_TESTS, *replies])
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github,
                                   context=self.context)
        self.repo_name = str(self.repo)

    def add(self, text=OLD, title="Staging", by=ALICE, **more):
        item = self.context.add(self.repo_name, title, text, by, **more)
        self.context.wait()
        return item

    def found(self, query="staging password"):
        return [p["text"] for p in self.context.search(query, [self.repo_name], 5)]

    def test_only_the_uploader_and_the_host_owner_may_replace_or_delete(self):
        self.start()
        item = self.add()
        with self.assertRaises(PermissionError):
            self.context.replace(item, "", NEW, BOB)
        with self.assertRaises(PermissionError):
            self.context.delete(item, BOB)
        self.context.replace(item, "", NEW, BOSS)
        self.context.wait()
        self.context.delete(item, ALICE)
        self.assertEqual(self.context.items(self.repo_name), [])
        self.assertEqual(self.found(), [])
        self.assertEqual([i["can_change"] for i in self.context.items(self.repo_name, ALICE)], [])

    def test_the_list_says_who_may_change_each_item(self):
        self.start()
        self.add()
        self.assertEqual([(i["added_by"], i["can_change"]) for i in self.context.items(self.repo_name, ALICE)], [(ALICE, True)])
        self.assertFalse(self.context.items(self.repo_name, BOB)[0]["can_change"])
        self.assertTrue(self.context.items(self.repo_name, BOSS)[0]["can_change"])

    def test_searches_see_only_the_new_version_and_the_old_vectors_go(self):
        self.start()
        item = self.add()
        self.context.replace(item, "", NEW, ALICE)
        self.context.wait()
        self.assertEqual([t for t in self.found() if "Monday" in t], [])
        self.assertTrue(any("Friday" in t for t in self.found()))
        self.assertEqual({p["payload"]["version"] for p in self.index.points.values()}, {2})

    def test_a_replacement_that_cannot_be_indexed_leaves_the_old_version_in_use(self):
        self.start()
        item = self.add()
        self.context.embedder = Broken()
        self.context.replace(item, "", NEW, ALICE)
        self.context.wait()
        self.context.embedder = HashEmbedder()
        [row] = self.context.items(self.repo_name)
        self.assertEqual(row["state"], "ready")
        self.assertIn("earlier version is still used", row["reason"])
        self.assertTrue(any("Monday" in t for t in self.found()))
        self.assertFalse(any("Friday" in t for t in self.found()))
        self.assertEqual(self.context.read(item, [self.repo_name])[1], OLD)

    def test_unchanged_content_is_not_embedded_again(self):
        self.start()
        item = self.add()
        before = self.embedder.calls
        self.assertIsNone(self.context.replace(item, "", OLD, ALICE))
        self.context.wait()
        self.assertEqual(self.embedder.calls, before)

    def test_an_item_still_being_indexed_cannot_be_replaced_yet(self):
        self.start()
        item = self.add()
        self.context._execute("UPDATE items SET state = 'indexing' WHERE id = ?", (item,))
        with self.assertRaisesRegex(ValueError, "still being indexed"):
            self.context.replace(item, "", NEW, ALICE)

    def test_secrets_binary_files_and_big_files_are_refused_and_names_are_only_labels(self):
        self.start()
        for name in (".env", ".env.local", "config/.env.production", "id_rsa", "server.pem", "my.key"):
            with self.assertRaisesRegex(ValueError, "secrets"):
                self.context.add(self.repo_name, "", "A=1", ALICE, name=name)
        with self.assertRaisesRegex(ValueError, "private key"):
            self.context.add(self.repo_name, "", "-----BEGIN OPENSSH PRIVATE KEY-----\nabc", ALICE, name="notes.txt")
        with self.assertRaisesRegex(ValueError, "not a text file"):
            self.context.add(self.repo_name, "", "abc\x00def", ALICE, name="a.bin")
        with self.assertRaisesRegex(ValueError, "a file may be 10.0 MB"):
            self.context.add(self.repo_name, "", "a" * (MAX_BYTES + 1), ALICE, name="big.txt")
        item = self.add("notes", "", name="../../etc/passwd")
        self.assertEqual(self.context.items(self.repo_name)[0]["title"], "passwd")
        self.assertEqual(self.context.read(item, [self.repo_name])[0], "passwd")

    def files(self):
        return sorted(str(f.relative_to(self.context.files)) for f in self.context.files.rglob("*") if f.is_file())

    def test_the_text_is_a_file_on_the_host_named_only_by_numbers_and_a_hash(self):
        self.start()
        item = self.add(OLD, "Staging", name="../../etc/passwd")
        digest = hashlib.sha256(OLD.encode()).hexdigest()
        self.assertEqual(self.files(), [f"{item}/{digest}.txt"])
        self.assertEqual((self.context.files / str(item) / f"{digest}.txt").read_text(), OLD)
        self.assertEqual(self.context._execute("SELECT text FROM items"), [("",)])  # not in the database
        self.assertFalse([f for f in self.tmp.rglob("*") if "passwd" in f.name])
        self.assertEqual(self.context.items(self.repo_name)[0]["chars"], len(OLD))

    def test_only_the_files_a_version_needs_are_kept_and_a_deleted_item_leaves_none(self):
        self.start()
        item = self.add()
        self.context.replace(item, "", NEW, ALICE)
        self.context.wait()
        self.assertEqual(len(self.files()), 1)  # the new text; the old file went with the old version
        self.context.embedder = Broken()
        self.context.replace(item, "", OLD, ALICE)
        self.context.wait()
        self.assertEqual(len(self.files()), 1)  # the change failed: the version in use is all that is kept
        self.assertEqual(self.context.read(item, [self.repo_name])[1], NEW)
        self.context.delete(item, ALICE)
        self.assertEqual(self.files(), [])

    def test_an_item_that_was_added_but_never_written_is_dropped_at_start(self):
        self.start()
        self.context._execute("INSERT INTO items (repo, title, text, hash, added_by, added_at, state) "
                              "VALUES ('x/y', 'half', '', '', 'a', 0, 'new')")
        self.assertEqual(Context(self.tmp / "events.db", HashEmbedder(), self.index).items("x/y"), [])

    def test_a_working_task_is_told_that_what_it_was_given_is_outdated(self):
        self.start(loop.NeedsPerson("no balance"))
        item = self.add()
        other = self.add(NEW, "Other repository", by=ALICE)
        task_id = self.service.submit(self.repo_name, "When does the staging password rotate?")
        self.assertEqual(self.service.task(task_id)["status"], "paused")
        self.service.replace_context(item, "", NEW, ALICE)
        self.context.wait()
        self.service.delete_context(other, ALICE)
        self.provider.replies = iter([base.say("done")])
        self.service.resume(task_id)
        system = self.provider.seen[-1][0]["text"]
        self.assertIn(f'item {item} "Staging" was replaced', system)
        self.assertIn(f'item {other} "Other repository" was deleted', system)
        self.assertIn("outdated: do not rely on them", system)

    def test_a_task_of_another_repository_is_not_told(self):
        self.start(loop.NeedsPerson("no balance"))
        item = self.add()
        task_id = self.service.submit(self.repo_name, "Look")
        self.context._execute("UPDATE items SET repo = 'someone/else' WHERE id = ?", (item,))
        self.service.replace_context(item, "", NEW, ALICE)
        self.assertFalse([e for e in self.service.events(task_id) if e["type"] == "context_outdated"])

    def test_the_index_can_be_rebuilt_from_what_the_host_keeps(self):
        self.start()
        self.add()
        self.add(NEW, "Second")
        self.context.index = self.index = MemoryIndex()  # the index was lost
        self.assertEqual(self.found(), [])
        self.context.rebuild()
        self.context.wait()
        self.assertEqual({i["state"] for i in self.context.items(self.repo_name)}, {"ready"})
        self.assertTrue(any("Monday" in t for t in self.found()))

    def test_items_from_the_first_version_of_the_store_are_indexed_again(self):
        self.start()
        path = f"{self.tmp / 'old.db'}.context"
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY AUTOINCREMENT, repo TEXT NOT NULL, title TEXT NOT NULL, "
                       "text TEXT NOT NULL, added_by TEXT NOT NULL, added_at REAL NOT NULL, state TEXT NOT NULL, reason TEXT)")
            db.execute("INSERT INTO items (repo, title, text, added_by, added_at, state) VALUES (?, 'Old', ?, ?, 0, 'ready')",
                       (self.repo_name, OLD, ALICE))
        store = Context(self.tmp / "old.db", HashEmbedder(), self.index)
        store.wait()
        self.assertEqual(store.items(self.repo_name)[0]["state"], "ready")
        self.assertTrue(store.search("staging password", [self.repo_name], 3))


class ContextFilesWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def test_identity_decides_who_may_replace_or_delete(self):
        store = Context(self.tmp / "events.db", HashEmbedder(), MemoryIndex(), owner=BOSS)
        service = TaskService(self.tmp / "events.db", Seeing([]), LocalSandbox, self.github, context=store)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: repo == "me/app")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        status, items, _ = self.ask("POST", "/api/context", {"repo": "me/app", "text": OLD, "name": "notes.md"}, ALICE)
        self.assertEqual((status, items[0]["title"], items[0]["can_change"]), (201, "notes.md", True))
        store.wait()
        item = items[0]["id"]
        self.assertEqual(self.ask("POST", "/api/context", {"repo": "me/app", "text": "A=1", "name": ".env"}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", f"/api/context/{item}/replace", {"text": NEW}, user=None)[0], 401)
        self.assertEqual(self.ask("POST", f"/api/context/{item}/replace", {"text": NEW}, BOB)[0], 403)
        self.assertEqual(self.ask("POST", f"/api/context/{item}/remove", {}, BOB)[0], 403)
        self.assertEqual(self.ask("POST", "/api/context/999/remove", {}, ALICE)[0], 404)
        self.assertEqual(self.ask("POST", f"/api/context/{item}/replace", {"text": NEW}, BOSS)[0], 200)
        store.wait()
        listed = self.ask("GET", "/api/context?repo=me/app", user=BOB)[1]
        self.assertEqual([(i["added_by"], i["can_change"]) for i in listed], [(ALICE, False)])
        self.assertEqual(self.ask("POST", f"/api/context/{item}/remove", {}, ALICE)[0], 200)
        self.assertEqual(self.ask("GET", "/api/context?repo=me/app", user=BOB)[1], [])


if __name__ == "__main__":
    unittest.main()
