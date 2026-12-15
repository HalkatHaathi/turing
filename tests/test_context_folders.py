"""Context folders: skipped files listed, a whole copy replaced, caps that refuse an upload whole."""
import threading
import unittest

from cloud_agent import loop
from cloud_agent.context import Context
from cloud_agent.fakes import HashEmbedder, LocalSandbox, MemoryIndex
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .test_context_files import Counting
from .test_context_items import Seeing

ALICE, BOB, BOSS = "alice@example.test", "bob@example.test", "boss@example.test"
REPO = "me/app"


def files(**named):
    return [{"path": path.replace("__", "/").replace("_md", ".md"), "text": text} for path, text in named.items()]


DOCS = [{"path": "intro.md", "text": "The deploy runs every Friday afternoon."},
        {"path": "guide/setup.md", "text": "Install the tool with the package manager first."}]


class FolderTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies):
        self.index, self.embedder = MemoryIndex(), Counting()
        self.context = Context(self.tmp / "events.db", self.embedder, self.index, owner=BOSS)
        self.provider = Seeing([base.NO_TESTS, *replies])
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github, context=self.context)

    def upload(self, name="docs", entries=DOCS, by=ALICE):
        done = self.context.add_folder(REPO, name, entries, by)
        self.context.wait()
        return done

    def titles(self):
        return sorted(i["title"] for i in self.context.items(REPO))

    def test_files_that_cannot_be_used_are_skipped_and_listed_with_reasons(self):
        self.start()
        done = self.upload(entries=[
            *DOCS, {"path": ".git/config", "text": "x"}, {"path": "node_modules/a/index.js", "text": "x"},
            {"path": "config/.env", "text": "A=1"}, {"path": "deploy.pem", "text": "x"},
            {"path": "paper.png", "text": None}, {"path": "package-lock.json", "text": "{}"},
            {"path": "notes.md", "text": "-----BEGIN RSA PRIVATE KEY-----\nabc"}, {"path": "empty.md", "text": " "},
            {"path": "../escape.md", "text": "x"}, {"path": "intro.md", "text": "again"}])
        reasons = dict(done["skipped"])
        self.assertEqual(done["added"], 2)
        self.assertIn("Git, dependency or build", reasons[".git/config"])
        self.assertIn("node_modules", reasons["node_modules/a/index.js"])
        self.assertIn("secrets", reasons["config/.env"])
        self.assertIn("secrets", reasons["deploy.pem"])
        self.assertIn("unsupported type (.png)", reasons["paper.png"])
        self.assertEqual(reasons["package-lock.json"], "a lock file")
        self.assertIn("private key", reasons["notes.md"])
        self.assertIn("give some text", reasons["empty.md"])
        self.assertEqual(reasons["intro.md"], "listed twice")
        self.assertNotIn("../escape.md", reasons)  # not even a path to name
        self.assertEqual(self.titles(), ["docs/guide/setup.md", "docs/intro.md"])

    def test_a_folder_of_nothing_usable_is_refused_with_the_first_reason(self):
        self.start()
        with self.assertRaisesRegex(ValueError, "no file of this folder can be used: a.png unsupported type"):
            self.context.add_folder(REPO, "x", [{"path": "a.png", "text": None}], ALICE)

    def test_several_folders_stay_apart_and_the_same_name_replaces_the_whole_copy(self):
        self.start()
        self.upload()
        self.upload("api", [{"path": "routes.md", "text": "Routes are listed in the router file."}])
        before = self.embedder.calls
        done = self.upload(entries=[{"path": "intro.md", "text": "The deploy now runs every Monday morning."},
                                    {"path": "faq.md", "text": "Questions people often ask are answered here."}])
        embedded = self.embedder.calls - before
        self.assertEqual((done["added"], done["replaced"], done["removed"]), (1, 1, 1))
        self.assertEqual(self.titles(), ["api/routes.md", "docs/faq.md", "docs/intro.md"])  # guide/setup.md is gone
        self.assertEqual(self.context.folders([REPO]), [("api", 1), ("docs", 2)])
        found = [p["text"] for p in self.context.search("deploy runs", [REPO], 5)]
        self.assertTrue(any("Monday" in t for t in found) and not any("Friday" in t for t in found))
        self.assertFalse([p for p in self.context.search("package manager install", [REPO], 5) if "Install" in p["text"]])
        self.assertEqual(embedded, 2)  # intro and faq only

    def test_an_identical_upload_embeds_nothing_again(self):
        self.start()
        self.upload()
        before = self.embedder.calls
        self.assertEqual(self.upload()["unchanged"], 2)
        self.assertEqual(self.embedder.calls, before)

    def test_only_the_uploader_or_the_host_owner_replaces_or_deletes_a_folder(self):
        self.start()
        self.upload()
        with self.assertRaises(PermissionError):
            self.context.add_folder(REPO, "docs", DOCS, BOB)
        with self.assertRaises(PermissionError):
            self.context.delete_folder(REPO, "docs", BOB)
        self.upload(by=BOSS)
        self.assertEqual(len(self.context.delete_folder(REPO, "docs", ALICE)), 2)
        self.assertEqual((self.titles(), self.index.points), ([], {}))

    def test_a_folder_still_being_indexed_cannot_be_replaced_yet(self):
        self.start()
        self.upload()
        self.context._execute("UPDATE items SET state = 'indexing'")
        with self.assertRaisesRegex(ValueError, "still being indexed"):
            self.context.add_folder(REPO, "docs", DOCS, ALICE)

    def test_caps_refuse_an_upload_whole_and_say_which(self):
        self.start()
        self.upload()
        count = lambda: (len(self.context.items(REPO)), self.context.usage(REPO)["bytes"])
        start = count()
        steps = [({"folder_files": 2}, [{"path": f"{n}.md", "text": "word " * 5} for n in range(3)], "may have 2 files"),
                 ({"folder_bytes": 100}, [{"path": "big.md", "text": "x" * 101}], "a folder may be 100 bytes"),
                 ({"repo_items": 2}, [{"path": "a.md", "text": "one more"}], "may have 2 items"),
                 ({"repo_bytes": 60}, [{"path": "a.md", "text": "one more file here"}], "a repository may hold 60 bytes"),
                 ({"host_bytes": 60}, [{"path": "a.md", "text": "one more file here"}], "this Host may keep 60 bytes")]
        for caps, entries, message in steps:
            self.context.set_caps(caps, BOSS)
            with self.assertRaisesRegex(ValueError, message):
                self.context.add_folder(REPO, "more", entries, ALICE)
            self.assertEqual(count(), start)  # nothing of it came in
            self.context.set_caps({k: v for k, v in __import__("cloud_agent.context").context.CAPS.items()}, BOSS)

    def test_a_replacement_counts_only_what_it_adds_to_the_copy_it_replaces(self):
        self.start()
        self.upload()
        used = self.context.usage(REPO)["bytes"]
        self.context.set_caps({"repo_bytes": used}, BOSS)
        self.upload()  # the same size in place of the same size: no more room needed
        with self.assertRaisesRegex(ValueError, "a repository may hold"):
            self.context.add_folder(REPO, "docs", [*DOCS, {"path": "more.md", "text": "extra text"}], ALICE)

    def test_task_and_single_file_caps_apply_too(self):
        self.start()
        self.context.set_caps({"task_bytes": 20, "file_bytes": 50}, BOSS)
        with self.assertRaisesRegex(ValueError, "a Task may hold"):
            self.context.add(REPO, "t", "word " * 8, ALICE, task="t1")
        with self.assertRaisesRegex(ValueError, "a file may be 50 bytes"):
            self.context.add(REPO, "t", "word " * 20, ALICE)

    def test_only_the_host_owner_changes_caps_and_only_known_ones_in_whole_numbers(self):
        self.start()
        with self.assertRaises(PermissionError):
            self.context.set_caps({"repo_items": 5}, ALICE)
        for bad in ({}, {"nothing": 1}, {"repo_items": 0}, {"repo_items": "5"}, {"repo_items": True}):
            with self.assertRaises(ValueError):
                self.context.set_caps(bad, BOSS)
        self.assertEqual(self.context.set_caps({"repo_items": 5}, BOSS)["repo_items"], 5)
        self.assertEqual(Context(self.tmp / "events.db", HashEmbedder(), self.index).caps()["repo_items"], 5)  # kept

    def test_usage_is_counted_for_a_repository_and_the_host(self):
        self.start()
        self.upload()
        self.context.add("other/repo", "x", "some text", ALICE)
        used = self.context.usage(REPO)
        self.assertEqual(used["items"], 2)
        self.assertEqual(used["bytes"], sum(len(d["text"]) for d in DOCS))
        self.assertEqual(used["host_bytes"], used["bytes"] + len("some text"))

    def test_the_agent_is_told_the_folder_names_and_counts_at_the_start(self):
        self.start(base.say("done"))
        repo = str(self.repo)
        self.context.add_folder(repo, "docs", DOCS, ALICE)
        self.context.add_folder(repo, "api", [{"path": "routes.md", "text": "Routes are listed in the router file."}], ALICE)
        self.context.wait()
        task_id = self.service.submit(repo, "Look at something else entirely", creator=ALICE)
        [event] = [e for e in self.service.events(task_id) if e["type"] == "context"]
        self.assertEqual(event["folders"], [{"name": "api", "items": 1}, {"name": "docs", "items": 2}])
        self.assertIn("Context folder docs: 2 files", self.provider.seen[-1][0]["text"])

    def test_a_working_task_is_told_a_folder_was_replaced_or_deleted(self):
        self.start(loop.NeedsPerson("no balance"))
        self.context.add_folder(str(self.repo), "docs", DOCS, ALICE)
        self.context.wait()
        task_id = self.service.submit(str(self.repo), "Look", creator=ALICE)
        self.service.replace_folder(str(self.repo), "docs", [DOCS[0]], ALICE)
        self.context.wait()
        self.service.delete_folder(str(self.repo), "docs", ALICE)
        self.provider.replies = iter([base.say("done")])
        self.service.resume(task_id)
        system = self.provider.seen[-1][0]["text"]
        self.assertIn('folder "docs" was replaced; folder "docs" was deleted', system)


class FolderWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def test_routes_check_identity_and_report_what_was_skipped(self):
        store = Context(self.tmp / "events.db", HashEmbedder(), MemoryIndex(), owner=BOSS)
        service = TaskService(self.tmp / "events.db", Seeing([]), LocalSandbox, self.github, context=store)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: repo == REPO)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        body = {"repo": REPO, "folder": "docs", "files": [*DOCS, {"path": ".env", "text": "A=1"}]}
        self.assertEqual(self.ask("POST", "/api/context/folder", body, user=None)[0], 401)
        status, done, _ = self.ask("POST", "/api/context/folder", body, ALICE)
        self.assertEqual((status, done["added"], done["skipped"][0]["path"]), (200, 2, ".env"))
        store.wait()
        self.assertEqual(self.ask("POST", "/api/context/folder", body, BOB)[0], 403)
        self.assertEqual(self.ask("POST", "/api/context/folder", {**body, "repo": "x/y"}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", "/api/context/folder", {**body, "files": []}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", "/api/context/folder/remove", {"repo": REPO, "folder": "docs"}, BOB)[0], 403)
        self.assertEqual(self.ask("POST", "/api/context/folder/remove", {"repo": REPO, "folder": "none"}, ALICE)[0], 404)
        listed = self.ask("GET", f"/api/context?repo={REPO}", user=BOB)[1]
        self.assertEqual([(i["folder"], i["path"]) for i in listed], [("docs", "intro.md"), ("docs", "guide/setup.md")])
        usage = self.ask("GET", f"/api/context/usage?repo={REPO}", user=BOB)[1]
        self.assertEqual((usage["usage"]["items"], usage["owner"], usage["caps"]["folder_files"]), (2, False, 500))
        self.assertTrue(self.ask("GET", f"/api/context/usage?repo={REPO}", user=BOSS)[1]["owner"])
        self.assertEqual(self.ask("POST", "/api/context/caps", {"caps": {"repo_items": 3}}, ALICE)[0], 403)
        self.assertEqual(self.ask("POST", "/api/context/caps", {"caps": {"repo_items": 0}}, BOSS)[0], 400)
        self.assertEqual(self.ask("POST", "/api/context/caps", {"caps": {"repo_items": 3}}, BOSS)[1]["repo_items"], 3)
        self.assertEqual(self.ask("POST", "/api/context/folder/remove", {"repo": REPO, "folder": "docs"}, ALICE)[0], 200)
        self.assertEqual(self.ask("GET", f"/api/context?repo={REPO}", user=BOB)[1], [])


if __name__ == "__main__":
    unittest.main()
