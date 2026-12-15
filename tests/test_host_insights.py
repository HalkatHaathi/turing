"""Host insights: what the Admin sees, and that no one else even learns it exists."""
import csv
import io
import tempfile
import unittest
from pathlib import Path

from cloud_agent import host_insights as hi
from cloud_agent import insights
from cloud_agent.insights import Insights
from cloud_agent.people import People
from cloud_agent.prices import Prices

from . import test_task_service as base
from . import test_web

NOW = 1_700_000_000.0
LISTING = {"claude-x": {"input_cost_per_token": 3e-6, "output_cost_per_token": 15e-6}}


class Clock:
    now = NOW

    def __call__(self):
        return self.now


class Feed:
    def setUp(self):
        self.clock = Clock()
        self.store = Insights(clock=self.clock)
        insights.use(self.store)
        self.addCleanup(insights.use, None)

    def calls(self, name, ok=0, error=0, kind="http_500", seconds=0.2):
        for _ in range(ok):
            self.store.record(name, "call", seconds)
        for _ in range(error):
            self.store.record(name, "call", seconds, "error", kind)

    def status(self, name):
        return next(i["status"] for i in hi.health(self.store, self.clock.now) if i["name"] == name)


class HealthTest(Feed, unittest.TestCase):
    def test_an_integration_is_ok_degraded_or_down_by_its_recent_calls(self):
        self.calls("github", ok=19, error=1)        # 95%: ok
        self.calls("qdrant", ok=8, error=2)         # 80% over 10 calls: degraded
        self.calls("provider", error=3)             # nothing worked in 3 calls: down
        self.calls("sandbox", ok=1, error=3)        # 4 calls is too few to say degraded, and one worked
        self.calls("prices", error=2)               # two calls say nothing
        self.assertEqual({n: self.status(n) for n in ("github", "qdrant", "provider", "sandbox", "prices")},
                         {"github": "ok", "qdrant": "degraded", "provider": "down", "sandbox": "ok", "prices": "ok"})

    def test_old_trouble_is_forgotten_and_the_counters_of_our_own_are_not_integrations(self):
        self.calls("provider", error=10)
        self.store.record("task", "pr", 0, "closed")
        self.store.record("model", "input", 0, target="claude-x", amount=5)
        self.clock.now += hi.HEALTH_WINDOW + 120
        self.assertEqual(hi.health(self.store, self.clock.now), [])
        self.assertEqual(hi.health(self.store, NOW - 2 * hi.HEALTH_WINDOW), [])  # before it happened

    def test_a_recovered_integration_is_no_longer_down_though_it_is_still_degraded(self):
        self.calls("provider", error=3)
        self.clock.now += hi.DOWN_WINDOW + 60
        self.calls("provider", ok=3)
        self.assertEqual(self.status("provider"), "degraded")  # 3 of 6 in 15 minutes

    def test_p95_is_the_bucket_that_holds_it(self):
        for seconds in [0.05] * 90 + [4] * 6 + [100] * 4:
            self.store.record("provider", "call", seconds)
        self.assertEqual(hi.p95(self.store.read(0)), 5)


class SummaryTest(Feed, unittest.TestCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.prices = Prices(Path(tmp.name) / "db", fetch=lambda: LISTING, clock=self.clock)
        self.prices.ensure("claude-x")
        self.prices.ensure("mystery")  # looked up, and not in the list
        self.people = People(bootstrap=["ada@example.test"], admins=["ada@example.test"])
        for login in ("ada", "bob"):
            self.people.admit(login, ["ada@example.test"] if login == "ada" else [])  # bob is let in by an invite
        self.people.db.execute("INSERT OR IGNORE INTO people VALUES ('bob', '[]', 0)")

    def test_the_summary_counts_teammates_tasks_integrations_and_an_estimated_cost(self):
        s = self.store
        for who, count in (("ada", 3), ("bob", 1)):
            for _ in range(count):
                s.record("task", "finished", 0, "pull_request_opened", who=who)
        s.record("task", "pr", 0, "merged_clean", who="ada")
        s.record("task", "pr", 0, "merged_edited", who="ada")
        s.record("task", "pr", 0, "closed", who="bob")
        s.record("signin", "active", 0, who="ada")
        s.record("signin", "session", 0, "started", who="ada")
        s.record("signin", "failure", 0, "error", "not_invited")
        for kind, n in (("input", 1_000_000), ("output", 100_000), ("cached", 0)):
            s.record("model", kind, 0, target="claude-x", amount=n)
        s.record("model", "input", 0, target="mystery", amount=50)
        self.calls("github", ok=19, error=1, kind="http_403")
        out = hi.summary(s, self.people, self.prices, self.clock.now, 7)
        self.assertEqual(out["teammates"]["total"], 2)
        self.assertEqual(out["teammates"]["active"], 1)
        self.assertEqual(out["teammates"]["failures"], {"not_invited": 1})
        self.assertEqual(out["teammates"]["sessions"]["started"], 1)
        self.assertEqual({t["login"]: (t["tasks"], t["merged"]) for t in out["teammates"]["list"]}, {"ada": (3, 2), "bob": (1, 0)})
        self.assertEqual(out["tasks"], {"finished": {"pull_request_opened": 4}, "pull_requests": {"merged_clean": 1, "merged_edited": 1, "closed": 1}})
        # 1M in at $3 and 100k out at $15, for 2 merged pull requests; the model with no price is named, not guessed
        self.assertEqual((out["cost"]["usd"], out["cost"]["per_merged_pr"], out["cost"]["unpriced"], out["cost"]["merged"]),
                         (4.5, 2.25, ["mystery"], 2))
        [github] = out["integrations"]
        self.assertEqual((github["name"], github["status"], github["calls"], github["success_rate"], github["failures"]),
                         ("github", "ok", 20, 0.95, {"http_403": 1}))

    def test_no_price_at_all_means_no_cost_not_zero(self):
        self.store.record("model", "input", 0, target="mystery", amount=50)
        out = hi.summary(self.store, self.people, self.prices, self.clock.now, 7)
        self.assertEqual((out["cost"]["usd"], out["cost"]["per_merged_pr"]), (None, None))

    def test_an_integration_quiet_for_a_while_is_idle_and_old_figures_are_outside_the_window(self):
        self.calls("qdrant", ok=2)
        self.clock.now += 3 * 86400
        out = hi.summary(self.store, self.people, self.prices, self.clock.now, 7)
        self.assertEqual([(i["name"], i["status"]) for i in out["integrations"]], [("qdrant", "idle")])
        out = hi.summary(self.store, self.people, self.prices, self.clock.now + 10 * 86400, 7)
        self.assertEqual(out["integrations"], [])

    def test_the_export_is_daily_rows_without_any_teammate_and_is_safe_to_open_in_a_spreadsheet(self):
        self.store.record("github", "api_get", 1.5, who="ada")
        self.store.record("github", "api_get", 1.5, "error", "-x")
        self.clock.now += 86400
        self.store.record("github", "api_get", 1.5)
        rows = list(csv.reader(io.StringIO(hi.export(self.store, self.clock.now, 7))))
        self.assertEqual(rows[0], ["day", "integration", "operation", "target", "outcome", "kind", "calls", "seconds", "amount"])
        self.assertEqual([(r[0], r[4], r[5], r[6]) for r in rows[1:]],
                         [("2023-11-14", "error", "'-x", "1"), ("2023-11-14", "ok", "", "1"), ("2023-11-15", "ok", "", "1")])
        self.assertNotIn(self.store.person_id("ada"), "\n".join(",".join(r) for r in rows))


class AdminOnlyTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    start, ask, introduce = (getattr(test_web.WebTest, n) for n in ("start", "ask", "introduce"))
    ADA, BOB = "alice@example.test", "bob@example.test"

    def test_only_an_admin_sees_host_insights_and_others_are_told_nothing(self):
        store = Insights()
        insights.use(store)
        self.addCleanup(insights.use, None)
        self.start()
        self.server.people.admins.add(self.ADA)
        store.record("github", "api_get", 0.2)
        status, out, _ = self.ask("GET", "/api/insights?days=7", user=self.ADA)
        self.assertEqual((status, out["integrations"][0]["name"], out["teammates"]["total"]), (200, "github", 2))
        status, text, response = self.ask("GET", "/api/insights/export.csv?days=7", user=self.ADA)
        self.assertEqual((status, response.getheader("Content-Type")), (200, "text/csv; charset=utf-8"))
        self.assertIn("github", text)
        self.assertIn("attachment", response.getheader("Content-Disposition"))
        for path in ("/api/insights", "/api/insights/export.csv"):
            self.assertEqual(self.ask("GET", path, user=self.BOB)[0], 404, path)
            self.assertEqual(self.ask("GET", path, user=None)[0], 401, path)
        self.assertEqual(self.ask("GET", "/api/insights?days=junk", user=self.ADA)[1]["days"], 7)
        self.assertEqual(self.ask("GET", "/api/insights?days=100000", user=self.ADA)[1]["days"], insights.DAILY_DAYS)
        self.assertEqual(self.ask("GET", "/api/me", user=self.ADA)[1], {"person": self.ADA, "admin": True})
        self.assertEqual(self.ask("GET", "/api/me", user=self.BOB)[1], {"person": self.BOB, "admin": False})

    def test_being_a_bootstrap_person_does_not_make_an_admin(self):
        self.start()
        self.assertEqual(self.ask("GET", "/api/insights", user=self.ADA)[0], 404)
        self.assertEqual(self.ask("GET", "/api/me", user=self.ADA)[1]["admin"], False)


if __name__ == "__main__":
    unittest.main()
