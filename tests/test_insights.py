"""Insights count what the Host did and keep nothing a Task said."""
import os
import tempfile
import unittest
import urllib.error

from cloud_agent import insights, qdrant
from cloud_agent.insights import Insights


class Clock:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now


class InsightsTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.store = Insights(clock=self.clock)
        insights.use(self.store)
        self.addCleanup(insights.use, None)

    def totals(self, **where):
        return {(r["integration"], r["operation"], r["outcome"], r["kind"]): r["calls"]
                for r in self.store.read(0, **where)}

    def test_counts_calls_and_errors_by_label(self):
        with insights.timed("github", "api_get"):
            pass
        with self.assertRaises(RuntimeError), insights.timed("github", "api_get"):
            raise RuntimeError("secret words")
        self.assertEqual(self.totals(), {("github", "api_get", "ok", ""): 1,
                                         ("github", "api_get", "error", "RuntimeError".lower()): 1})

    def test_status_becomes_a_kind(self):
        class Refused(Exception):
            status = 404
        with self.assertRaises(Refused), insights.timed("github", "api_get"):
            raise Refused("GitHub answered 404: acme/secret-repo")
        self.assertIn(("github", "api_get", "error", "http_404"), self.totals())

    def test_what_is_not_a_plain_label_is_not_stored(self):
        self.store.record("github", "acme/secret-repo", 0.1, "error", "token ghp_abc leaked", "me@example.com")
        self.store.record("github", "clone", 0.1, who="someone")
        text = repr(self.store.read(0))
        for hidden in ("secret-repo", "ghp_abc", "me@example.com", "someone"):
            self.assertNotIn(hidden, text)
        who = {r["who"] for r in self.store.read(0)}
        self.assertEqual(who, {"", self.store.person_id("someone")})
        self.assertEqual(self.store.person_id("SomeOne "), self.store.person_id("someone"))
        self.assertNotEqual(self.store.person_id("someone"), Insights().person_id("someone"))

    def test_the_file_holds_no_content(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "db.insights")
            store = Insights(path)
            store.record("provider", "complete", 1, "error", "fix the login bug in acme/payroll", "api.example.com", "ada@example.com")
            store.prune()
            with open(path, "rb") as file:
                data = file.read()
            store.db.close()
        for hidden in (b"payroll", b"login bug", b"ada@example.com"):
            self.assertNotIn(hidden, data)

    def test_latency_is_kept_in_buckets(self):
        self.store.record("provider", "complete", 0.05)
        self.store.record("provider", "complete", 30)
        self.store.record("provider", "complete", 99999)
        self.assertEqual(sorted(r["bucket"] for r in self.store.read(0)), [0.1, 60, 3600])

    def test_counts_are_added_up_per_minute_and_survive_a_flush(self):
        for _ in range(3):
            self.store.record("qdrant", "post", 1)
        self.clock.now += 120
        self.store.record("qdrant", "post", 1)
        self.assertEqual(self.totals(), {("qdrant", "post", "ok", ""): 4})
        self.assertEqual(self.store.read(self.clock.now - 60)[0]["calls"], 1)
        self.assertEqual(self.store.read(0, integration="github"), [])

    def test_minutes_become_days_and_days_expire(self):
        self.store.record("github", "api_get", 1)
        self.clock.now += 91 * 86400
        self.store.prune()
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM minute").fetchone()[0], 0)
        self.assertEqual(self.totals(), {("github", "api_get", "ok", ""): 1})
        self.clock.now += 400 * 86400
        self.store.prune()
        self.assertEqual(self.totals(), {})

    def test_nothing_is_recorded_without_a_store(self):
        insights.use(None)
        with insights.timed("github", "api_get"):
            pass
        self.assertEqual(self.store.read(0), [])

    def test_a_seam_records_its_calls(self):
        with self.assertRaises(RuntimeError):
            qdrant.Qdrant("http://127.0.0.1:1", "key")._call("GET", "/collections")
        self.assertEqual(self.totals(), {("qdrant", "get", "error", "runtimeerror"): 1})
