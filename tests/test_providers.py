"""Each person's Providers: encrypted keys, and switching one on a paused Task."""
import json
import os
import sqlite3
import stat
import unittest

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.loop import NeedsPerson
from cloud_agent.provider import AnthropicProvider, OpenAIProvider
from cloud_agent.providers import ProviderStore
from cloud_agent.service import TaskService

from . import test_task_service as base

SECRET = "sk-test-very-secret-123"


class ProvidersTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def store(self, make=None):
        return ProviderStore(self.tmp / "events.db", make=make)

    def test_keys_are_stored_encrypted_and_never_listed(self):
        store = self.store()
        store.add("alice", "claude", "anthropic", "claude-x", SECRET)
        store.add("alice", "other", "openai", "llama", "other-secret", base_url="https://models.example.test/v1")
        [shown] = [p for p in store.names("alice") if p["name"] == "claude"]
        self.assertEqual((shown["format"], shown["model"]), ("anthropic", "claude-x"))
        self.assertNotIn(SECRET, json.dumps(store.names("alice")))
        self.assertEqual(store.names("bob"), [])
        for path in self.tmp.iterdir():
            if path.is_file():
                self.assertNotIn(SECRET.encode(), path.read_bytes(), path)
        self.assertEqual(stat.S_IMODE(os.stat(f"{self.tmp / 'events.db'}.key").st_mode), 0o600)
        self.assertIsInstance(store.build("alice", "claude"), AnthropicProvider)
        self.assertIsInstance(store.build("alice", "other"), OpenAIProvider)
        with self.assertRaises(KeyError):
            store.build("bob", "claude")

    def test_the_context_window_and_starting_point_are_kept(self):
        store = self.store()
        store.add("alice", "known", "anthropic", "claude-sonnet-5-5", SECRET)
        store.add("alice", "small", "openai", "llama", SECRET, window=32_000, compact_at=30)
        shown = {p["name"]: (p["window"], p["compact_at"]) for p in store.names("alice")}
        self.assertEqual(shown, {"known": (1_000_000, 50), "small": (32_000, 30)})
        built = store.build("alice", "small")
        self.assertEqual((built.window, built.compact_at), (32_000, 0.3))
        for bad in ({"window": 100}, {"window": "big"}, {"compact_at": 90}, {"compact_at": 5}):
            with self.assertRaises(ValueError, msg=bad):
                store.add("alice", "x", "openai", "llama", SECRET, **bad)

    def test_providers_saved_before_the_window_existed_still_work(self):
        db = sqlite3.connect(f"{self.tmp / 'events.db'}.providers")
        db.execute("CREATE TABLE providers (owner TEXT, name TEXT, format TEXT, model TEXT, "
                   "base_url TEXT, key BLOB, PRIMARY KEY (owner, name))")
        db.execute("INSERT INTO providers VALUES ('alice', 'old', 'openai', 'llama', '', x'00')")
        db.commit()
        db.close()
        [shown] = self.store().names("alice")
        self.assertEqual((shown["window"], shown["compact_at"]), (128_000, 50))

    def test_a_copy_of_the_database_without_the_master_key_is_useless(self):
        self.store().add("alice", "claude", "anthropic", "claude-x", SECRET)
        os.remove(f"{self.tmp / 'events.db'}.key")
        with self.assertRaises(RuntimeError):
            self.store().build("alice", "claude")

    def test_bad_settings_are_refused_and_a_name_can_be_replaced_or_removed(self):
        store = self.store()
        for args in (("claude", "other", "m", "k"), ("", "openai", "m", "k"), ("c", "openai", "", "k"),
                     ("c", "openai", "m", "")):
            with self.assertRaises(ValueError):
                store.add("alice", *args)
        with self.assertRaises(ValueError):
            store.add("alice", "web", "openai", "m", "k", base_url="http://example.test/v1")  # not https
        for url in ("http://localhost:11434/v1", "https://127.0.0.1/v1", "https://192.168.1.5/v1",
                    "https://169.254.169.254/", "https://box.local/v1", "https://[::1]/v1"):
            with self.assertRaises(ValueError, msg=url):
                store.add("alice", "web", "openai", "m", "k", base_url=url)
        store.add("alice", "c", "openai", "m1", "k1")
        store.add("alice", "c", "openai", "m2", "k2")
        self.assertEqual([p["model"] for p in store.names("alice")], ["m2"])
        store.remove("alice", "c")
        self.assertEqual(store.names("alice"), [])

    def fakes(self):
        used = []  # the keys of the Providers that were actually asked

        class Fake(ScriptedProvider):
            def __init__(self, key, replies):
                super().__init__(replies)
                self.key = key

            def complete(self, messages, tools):
                used.append(self.key)
                return super().complete(messages, tools)

        def make(format, model, key, base_url):
            if key == "bad-key":
                return Fake(key, [NeedsPerson("the Provider answered 401")])
            return Fake(key, [base.NO_TESTS, base.call("write_file", path="a.txt", content="x"), base.say("Done.")])
        return used, make

    def test_a_task_uses_the_providers_of_its_creator_and_a_switch_rescues_a_paused_one(self):
        used, make = self.fakes()
        store = self.store(make)
        store.add("alice", "broken", "openai", "m", "bad-key")
        store.add("alice", "good", "anthropic", "m", "good-key")
        store.add("bob", "bobs", "openai", "m", "bob-key")
        service = TaskService(self.tmp / "events.db", None, LocalSandbox, self.github, providers=store)
        with self.assertRaises(ValueError):  # not hers
            service.submit(str(self.repo), "Greet", creator="alice", provider="bobs")
        task_id = service.submit(str(self.repo), "Greet", creator="alice", provider="broken")
        task = service.task(task_id)
        self.assertEqual((task["status"], task["provider"]), ("paused", "broken"), task)
        with self.assertRaises(ValueError):
            service.switch_provider(task_id, "bobs")
        service.switch_provider(task_id, "good")
        self.assertEqual(service.task(task_id)["provider"], "good")
        service.resume(task_id)
        task = service.task(task_id)
        self.assertEqual((task["status"], set(used)), ("pull_request_opened", {"bad-key", "good-key"}), task)
        self.assertNotIn("good-key", json.dumps(service.events(task_id)))
        self.assertNotIn("bad-key", json.dumps(service.events(task_id)))

    def test_a_task_without_a_provider_pauses_instead_of_crashing(self):
        used, make = self.fakes()
        store = self.store(make)
        store.add("alice", "good", "anthropic", "m", "good-key")
        service = TaskService(self.tmp / "events.db", None, LocalSandbox, self.github, providers=store)
        task = service.task(service.submit(str(self.repo), "Greet", creator="alice"))
        self.assertEqual(task["status"], "paused", task)
        service.switch_provider(task["id"], "good")
        service.resume(task["id"])
        self.assertEqual(service.task(task["id"])["status"], "pull_request_opened")

    def test_only_a_paused_task_can_switch(self):
        used, make = self.fakes()
        store = self.store(make)
        store.add("alice", "good", "anthropic", "m", "good-key")
        service = TaskService(self.tmp / "events.db", None, LocalSandbox, self.github, providers=store)
        task_id = service.submit(str(self.repo), "Greet", creator="alice", provider="good")
        with self.assertRaises(ValueError):
            service.switch_provider(task_id, "good")


if __name__ == "__main__":
    unittest.main()
