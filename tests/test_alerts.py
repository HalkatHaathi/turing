"""Alert rules: each fires after two bad checks, says once when it recovers, and keeps quiet for an hour unless worse."""
import json
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

from cloud_agent import alerts, insights
from cloud_agent.alerts import RULES, Alerts
from cloud_agent.insights import Insights
from cloud_agent.prices import STALE, Prices
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base
from . import test_web

ADMIN_HOOK = "https://hooks.slack.com/services/T000/B000/adminsecret"
ADA_HOOK = "https://hooks.slack.com/services/T111/B111/adasecret"
NOW = 1_700_000_000.0
LISTING = {"claude-x": {"input_cost_per_token": 3e-6, "output_cost_per_token": 15e-6}}


class Clock:
    now = NOW

    def __call__(self):
        return self.now


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.clock, self.sent, self.probe = Clock(), [], {}
        self.store = Insights(clock=self.clock)
        insights.use(self.store)
        self.addCleanup(insights.use, None)
        self.prices = Prices(self.dir / "db", fetch=lambda: LISTING, clock=self.clock)
        self.alerts = Alerts(self.dir / "db", self.store, self.prices, ADMIN_HOOK, "https://host.test", self.clock,
                             send=lambda hook, text: self.sent.append((hook, text)), sync=True, probe=lambda now: self.probe)

    def check(self, times=1, step=60):
        for _ in range(times):
            self.alerts.evaluate(self.clock.now)
            self.clock.now += step

    def calls(self, name, ok=0, error=0, seconds=0.2, operation="call"):
        for _ in range(ok):
            self.store.record(name, operation, seconds)
        for _ in range(error):
            self.store.record(name, operation, seconds, "error", "http_500")

    def texts(self, tag=None):
        return [t for _, t in self.sent if tag is None or t.startswith(f"[{tag}]")]


class StateTest(Base):
    def test_a_rule_speaks_on_the_second_bad_check_once_and_again_when_it_recovers(self):
        self.calls("github", ok=6, error=6)
        self.check()
        self.assertEqual(self.sent, [])  # one bad check says nothing
        self.check(3)
        [(hook, text)] = self.sent
        self.assertEqual(hook, ADMIN_HOOK)
        self.assertEqual(text, "[ALERT] Success rate of an integration is low · github · now 50%, limit 95% over 15 min · https://host.test/#/host")
        self.clock.now += 1000  # the calls are out of the window: nothing is wrong any more
        self.check(2)
        self.assertEqual(len(self.texts("RECOVERED")), 1)
        self.assertEqual(self.texts("RECOVERED")[0], "[RECOVERED] Success rate of an integration is low · github · back to normal · https://host.test/#/host")

    def test_too_few_calls_say_nothing(self):
        self.calls("github", error=4)  # four calls: the success rule needs five (the down rule has its own)
        self.check(3)
        self.assertEqual(self.texts(), ["[ALERT] An integration has had no success (successes in the window) · github · now 0, limit 1 over 5 min · https://host.test/#/host"])

    def test_after_recovering_it_keeps_quiet_for_an_hour_unless_it_is_worse(self):
        self.calls("github", ok=6, error=6)
        self.check(2)
        self.clock.now += 1000
        self.check(2)  # recovered
        self.sent.clear()
        self.calls("github", ok=6, error=6)  # just as bad again, within the hour
        self.check(3)
        self.assertEqual(self.sent, [])
        self.clock.now += 1000
        self.check(2)  # and its recovery is not announced either: nobody heard it start
        self.assertEqual(self.sent, [])
        self.calls("github", ok=1, error=11)  # clearly worse than when it spoke
        self.check(3)
        self.assertEqual(len(self.texts("ALERT")), 1)

    def test_it_speaks_again_after_an_hour(self):
        self.calls("github", ok=6, error=6)
        self.check(2)
        self.clock.now += 1000
        self.check(2)
        self.clock.now += alerts.MUTE
        self.sent.clear()
        self.calls("github", ok=6, error=6)
        self.check(3)
        self.assertEqual(len(self.texts("ALERT")), 1)

    def test_a_rule_that_gets_clearly_worse_while_firing_says_so_once(self):
        self.calls("github", ok=7, error=5)
        self.check(2)
        self.calls("github", error=30)
        self.check(3)
        self.assertEqual([t.split("]")[0] for t in self.texts()], ["[ALERT", "[WORSE"])

    def test_state_survives_a_restart(self):
        self.calls("github", ok=6, error=6)
        self.check(2)
        again = Alerts(self.dir / "db", self.store, self.prices, ADMIN_HOOK, "https://host.test", self.clock,
                       send=lambda h, t: self.sent.append((h, t)), sync=True)
        self.sent.clear()
        again.evaluate(self.clock.now)
        self.assertEqual(self.sent, [])  # it is already firing, and has said so

    def test_a_switched_off_rule_is_silent_and_a_changed_level_is_judged_afresh(self):
        self.calls("github", ok=9, error=3)  # 75%
        self.alerts.set_rule("integration_success", enabled=False)
        self.alerts.set_rule("integration_down", enabled=False)
        self.check(3)
        self.assertEqual(self.sent, [])
        self.alerts.set_rule("integration_success", enabled=True, level=0.5)  # 75% is fine for 50%
        self.check(3)
        self.assertEqual(self.sent, [])
        self.alerts.set_rule("integration_success", level=0.8, window=600)
        self.check(3)
        self.assertEqual(len(self.texts("ALERT")), 1)
        self.assertIn("over 10 min", self.texts("ALERT")[0])

    def test_the_interval_is_respected_by_tick(self):
        self.calls("github", ok=6, error=6)
        for _ in range(5):
            self.alerts.tick()  # the clock does not move: one check
        self.assertEqual(self.alerts.last, NOW)
        self.assertEqual(self.sent, [])


class RuleTest(Base):
    """Every rule in the catalogue, made bad and then good again."""

    def scenarios(self):
        s = self.store

        def model(inp, cached=0, out=0, name="claude-x"):
            for op, n in (("input", inp), ("cached", cached), ("output", out)):
                s.record("model", op, 0, target=name, amount=n)

        def prices_stale():
            self.prices._execute("INSERT OR REPLACE INTO prices VALUES ('', 'claude-x', 3, 15, NULL, ?)", (self.clock.now - 20 * 86400,))
            self.prices.fetch = lambda: (_ for _ in ()).throw(OSError("away"))

        def fix_prices():
            self.prices.fetch = lambda: LISTING
            self.clock.now += 4000  # past the hour a failed fetch is left alone

        def full():
            self.probe = {"running": 3, "max": 3}

        def spend():
            self.alerts.set_rule("daily_spend", level=1.0)
            model(1_000_000)

        # rule: (make it bad, make it good again)
        return {
            "integration_success": (lambda: self.calls("github", ok=5, error=5), None),
            "integration_down": (lambda: self.calls("qdrant", error=4), None),
            "provider_errors": (lambda: self.calls("provider", ok=5, error=10), None),
            "provider_slow": (lambda: self.calls("provider", ok=12, seconds=100), None),
            "sandbox_failures": (lambda: self.calls("sandbox", ok=8, error=4, operation="start"), None),
            "sandbox_slow": (lambda: self.calls("sandbox", ok=12, seconds=100, operation="start"), None),
            "cache_low": (lambda: model(200_000, cached=10_000), None),
            "queue_full": (full, lambda: self.probe.update(running=1)),
            "interrupted": (lambda: s.record("event", "interrupted", 0), None),
            "delivery_failures": (lambda: ([s.record("event", "pr_failed", 0) for _ in range(3)],
                                           [s.record("task", "finished", 0, "pull_request_opened") for _ in range(4)]), None),
            "merge_rate": (lambda: ([s.record("task", "pr", 0, "merged_clean") for _ in range(2)],
                                    [s.record("task", "pr", 0, "closed") for _ in range(10)]), None),
            "risky_rejected": (lambda: ([s.record("event", "approval", 0, "rejected") for _ in range(4)],
                                        [s.record("event", "approval", 0, "allowed") for _ in range(2)]), None),
            "signin_failures": (lambda: [s.record("signin", "failure", 0, "error", "bad_state") for _ in range(6)], None),
            "storage_full": (lambda: self.probe.update(storage=0.9), lambda: self.probe.update(storage=0.1)),
            "prices_stale": (prices_stale, fix_prices),
            "daily_spend": (spend, None),
        }

    def test_every_admin_rule_fires_after_two_checks_and_says_when_it_recovered(self):
        scenarios = self.scenarios()
        self.assertEqual(set(scenarios), {k for k, r in RULES.items() if r["audience"] == "admin"})  # none left out
        for rule_id, (bad, good) in scenarios.items():
            with self.subTest(rule_id):
                self.tearDown_state()
                self.sent.clear()
                bad()
                self.check(1)
                if rule_id == "queue_full":
                    self.clock.now += 700  # saturated since the first check; every check after sees how long
                    self.check(2)
                else:
                    self.check(2)
                fired = [t for t in self.texts("ALERT") if RULES[rule_id]["label"] in t]
                self.assertEqual(len(fired), 1, (rule_id, self.texts()))
                self.assertTrue(fired[0].endswith("https://host.test/#/host"), fired[0])
                (good or (lambda: setattr(self.clock, "now", self.clock.now + 9 * 86400)))()
                self.check(2)
                back = [t for t in self.texts("RECOVERED") if RULES[rule_id]["label"] in t]
                self.assertEqual(len(back), 1, (rule_id, self.texts()))

    def tearDown_state(self):
        """A clean slate between rules: no counters, no state, a rested clock."""
        self.store.pending.clear()
        self.store.db.execute("DELETE FROM minute")
        self.alerts._execute("DELETE FROM state")
        self.alerts._execute("DELETE FROM rules")
        self.alerts.saturated, self.probe = None, {}
        self.clock.now += 40 * 86400
        self.prices._execute("DELETE FROM prices")
        self.prices.fetch = lambda: LISTING
        self.prices.failed.clear()
        self.prices.ensure("claude-x")

    def test_spend_has_no_budget_until_one_is_set(self):
        self.assertFalse(next(r for r in self.alerts.rules() if r["id"] == "daily_spend")["enabled"])
        self.alerts.set_rule("daily_spend", level=5)
        self.assertTrue(next(r for r in self.alerts.rules() if r["id"] == "daily_spend")["enabled"])


class OwnerTest(Base):
    def setUp(self):
        super().setUp()
        self.alerts.set_hook("ada", ADA_HOOK)

    def task(self, **more):
        return {"id": "c058d6024f3d", "owner": "ada", "approval_wait": None, "usd": None, "steps": 10, "compactions": 0, **more}

    def test_nothing_is_sent_to_an_owner_who_has_not_asked(self):
        self.probe = {"tasks": [self.task(approval_wait=900)]}
        self.check(3)
        self.alerts.notify("task_finished", "ada", "c058d6024f3d", "failed")
        self.assertEqual(self.sent, [])

    def test_a_waiting_approval_fires_to_the_owner_alone_with_a_link_and_no_content(self):
        self.alerts.set_rule("approval_waiting", "ada", enabled=True)
        self.probe = {"tasks": [self.task(approval_wait=900), self.task(id="aaaaaaaaaaaa", owner="bob", approval_wait=900)]}
        self.check(2)
        self.assertEqual(self.sent, [(ADA_HOOK, "[ALERT] A risky command has waited for you · c058d6024f3d · now 15 min, limit 10 min · "
                                                 "https://host.test/#/tasks/c058d6024f3d")])
        self.probe = {"tasks": []}  # the Task is no longer waiting
        self.check(1)
        self.assertEqual([t.split("]")[0] for t in self.texts()], ["[ALERT", "[RECOVERED"])

    def test_an_owner_sets_their_own_level_for_cost_steps_and_summaries(self):
        for rule_id, level, value in (("task_cost", 1.5, {"usd": 2.0}), ("task_steps", 50, {"steps": 60}), ("task_compactions", 1, {"compactions": 2})):
            self.sent.clear()
            self.alerts.set_rule(rule_id, "ada", enabled=True, level=level)
            self.probe = {"tasks": [self.task(**value)]}
            self.check(2)
            self.assertEqual(len(self.texts("ALERT")), 1, rule_id)
            self.alerts.set_rule(rule_id, "ada", enabled=False)

    def test_events_are_sent_only_to_those_who_asked_for_that_kind(self):
        self.alerts.set_rule("task_finished", "ada", enabled=True)
        self.alerts.notify("task_finished", "ada", "c058d6024f3d", "pull_request_opened")
        self.alerts.notify("pr_ended", "ada", "c058d6024f3d", "merged_clean")
        self.alerts.notify("task_finished", "bob", "c058d6024f3d", "failed")
        self.assertEqual(self.sent, [(ADA_HOOK, "A Task finished or failed: pull request opened · https://host.test/#/tasks/c058d6024f3d")])

    def test_what_is_not_a_plain_word_never_reaches_slack(self):
        self.alerts.set_rule("task_finished", "ada", enabled=True)
        self.alerts.notify("task_finished", "ada", "fix the login bug in acme/payroll", "failed: ada@example.test")
        [(_, text)] = self.sent
        for hidden in ("login", "payroll", "ada@"):
            self.assertNotIn(hidden, text)

    def test_the_hook_is_kept_encrypted_and_only_a_slack_address_is_taken(self):
        self.assertTrue(self.alerts.has_hook("ada"))
        self.assertNotIn(b"adasecret", Path(f"{self.dir}/db.alerts").read_bytes())
        for bad in ("https://evil.example/services/T/B/x", "http://hooks.slack.com/services/T/B/x", "hooks.slack.com", "https://hooks.slack.com/services/T/B"):
            with self.assertRaises(ValueError):
                self.alerts.set_hook("ada", bad)
        self.alerts.set_hook("ada", "")
        self.assertFalse(self.alerts.has_hook("ada"))

    def test_a_test_message_goes_to_the_persons_own_hook_or_says_none_is_set(self):
        self.alerts.test("ada")
        self.assertEqual(self.sent[0][0], ADA_HOOK)
        self.alerts.test()
        self.assertEqual(self.sent[1][0], ADMIN_HOOK)
        with self.assertRaises(ValueError):
            self.alerts.test("bob")

    def test_rules_are_each_audiences_own(self):
        self.assertTrue(all(r["audience"] == "owner" for r in self.alerts.rules("ada")))
        self.assertTrue(all(r["audience"] == "admin" for r in self.alerts.rules()))
        with self.assertRaises(ValueError):
            self.alerts.set_rule("integration_success", "ada", enabled=True)  # an Owner cannot touch the Host's rules
        with self.assertRaises(ValueError):
            self.alerts.set_rule("task_cost", enabled=True)
        with self.assertRaises(ValueError):
            self.alerts.set_rule("task_finished", "ada", level=3)  # an event has no level
        with self.assertRaises(ValueError):
            self.alerts.set_rule("integration_success", window=5)


class ReasonTest(Base):
    def test_the_admins_alert_carries_the_latest_checked_reason_and_an_owners_does_not(self):
        from cloud_agent.failures import FailureLog
        log = FailureLog(self.dir / "db", self.store, lambda login, text: "Bad credentials <@everyone> & co", clock=self.clock, sync=True)
        log.record("github", "api_get", "http_401", "Bad credentials", "ada")
        self.alerts.failures = log
        self.calls("github", ok=6, error=6)
        self.check(2)
        self.assertIn(" · why: Bad credentials (@everyone) + co · ", self.texts("ALERT")[0])
        self.clock.now += 1000
        self.check(2)
        self.assertNotIn("why:", self.texts("RECOVERED")[0])
        self.alerts.set_hook("ada", ADA_HOOK)
        self.alerts.set_rule("approval_waiting", "ada", enabled=True)
        self.probe = {"tasks": [{"id": "c058d6024f3d", "owner": "ada", "approval_wait": 900, "usd": None, "steps": 1, "compactions": 0}]}
        self.sent.clear()
        self.check(2)
        self.assertNotIn("why:", self.sent[0][1])


class DigestTest(Base):
    MONDAY_9 = time.mktime((2026, 12, 14, 9, 0, 0, 0, 0, -1))  # a Monday

    def feed(self):
        self.clock.now = self.MONDAY_9
        for _ in range(3):
            self.store.record("task", "finished", 0, "pull_request_opened", who="p1")
        self.store.record("task", "pr", 0, "merged_clean", who="p1")
        self.calls("github", ok=8, error=2)
        self.calls("qdrant", ok=1, error=1)
        for op, n in (("input", 1_000_000), ("output", 100_000), ("cached", 0)):
            self.store.record("model", op, 0, target="claude-x", amount=n)
        self.prices.ensure("claude-x")

    def test_it_says_the_week_in_counts_and_names_only(self):
        self.feed()
        text = self.alerts.digest(self.clock.now)
        self.assertEqual(text.split("\n"), [
            "Weekly digest · 3 Tasks finished · 0 of 0 Teammates active",
            "Pull requests: 1 merged clean",
            "Estimated spend $4.50 · $1.50 per Task · $4.50 per merged pull request",
            "Most failing integration: github (2 of 10 calls)",
            "https://host.test/#/host"])

    def test_it_is_sent_once_on_monday_morning_and_not_before_eight_or_on_other_days(self):
        self.feed()
        self.clock.now = self.MONDAY_9 - 2 * 3600
        self.alerts.weekly(self.clock.now)
        self.alerts.weekly(self.MONDAY_9 + 86400)  # Tuesday
        self.assertEqual(self.sent, [])
        self.alerts.weekly(self.MONDAY_9)
        self.alerts.weekly(self.MONDAY_9 + 600)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0][0], ADMIN_HOOK)
        self.alerts.weekly(self.MONDAY_9 + 7 * 86400)  # next Monday
        self.assertEqual(len(self.sent), 2)

    def test_without_a_webhook_nothing_is_sent_and_a_failed_send_is_tried_again(self):
        self.feed()
        self.alerts.admin_hook = None
        self.alerts.weekly(self.MONDAY_9)
        self.assertEqual(self.sent, [])
        self.alerts.admin_hook = ADMIN_HOOK
        self.alerts.send = lambda *a: (_ for _ in ()).throw(RuntimeError("Slack answered 500"))
        self.alerts.weekly(self.MONDAY_9)
        self.alerts.send = lambda hook, text: self.sent.append((hook, text))
        self.alerts.weekly(self.MONDAY_9 + 60)
        self.assertEqual(len(self.sent), 1)

    def test_it_holds_no_login_repo_or_email(self):
        self.feed()
        self.alerts.people = type("P", (), {"logins": staticmethod(lambda: ["ada@example.test"])})()
        self.store.record("github", "api_get", 0.1, "error", "acme/payroll")  # a label that is not a plain word
        text = self.alerts.digest(self.clock.now)
        for hidden in ("ada", "@", "payroll", "acme"):
            self.assertNotIn(hidden, text)


class ServiceTest(unittest.TestCase):
    """The Host tells an Owner what happened to their Task, and a Task at work shows in the probe."""
    setUp_repo, service = base.TaskServiceTest.setUp, base.TaskServiceTest.service

    def setUp(self):
        self.setUp_repo()
        self.store = Insights()
        insights.use(self.store)
        self.addCleanup(insights.use, None)
        self.sent = []
        self.alerts = Alerts(self.tmp / "events.db", self.store, None, ADMIN_HOOK, "https://host.test",
                             send=lambda hook, text: self.sent.append((hook, text)), sync=True)
        self.alerts.set_hook("ada", ADA_HOOK)

    def host(self, sandbox=LocalSandbox):
        return TaskService(self.tmp / "events.db", ScriptedProvider([base.NO_TESTS, base.call("write_file", path="greeting.txt", content="hi\n"),
                                                                    base.say("Done.")]), sandbox, self.github, alerts=self.alerts)

    def test_an_owner_hears_once_that_a_sandbox_could_not_start_and_that_the_task_is_resuming(self):
        class Broken(LocalSandbox):
            def __enter__(self):
                raise OSError("docker is not running")

        for rule in ("sandbox_failed", "sandbox_lost"):
            self.alerts.set_rule(rule, "ada", enabled=True)
        with unittest.mock.patch("cloud_agent.service.RETRY_WAIT", 0):
            service = self.host(Broken)
            task_id = service.submit(str(self.repo), "Fix the secret payroll bug", creator="ada")
        self.assertEqual(service.task(task_id)["status"], "paused")  # it was tried again, and then gave up
        self.assertEqual([(h, t) for h, t in self.sent], [
            (ADA_HOOK, f"A Sandbox could not start for your Task: oserror · https://host.test/#/tasks/{task_id}"),
            (ADA_HOOK, f"Your Task's Sandbox was lost (the Host or Sandbox stopped) and the Task is being resumed: resuming · https://host.test/#/tasks/{task_id}")])
        for hidden in ("payroll", "docker"):
            self.assertNotIn(hidden, " ".join(t for _, t in self.sent))

    def test_a_slow_sandbox_is_told_only_to_the_owner_whose_level_it_passes(self):
        class Slow(LocalSandbox):
            def __enter__(self):
                time.sleep(1.2)
                return super().__enter__()

        self.alerts.set_rule("task_sandbox_slow", "ada", enabled=True, level=1)
        self.alerts.set_hook("bob", ADA_HOOK.replace("adasecret", "bobsecret"))
        self.alerts.set_rule("task_sandbox_slow", "bob", enabled=True, level=100)
        self.host(Slow).submit(str(self.repo), "Greet", creator="ada")
        self.host(Slow).submit(str(self.repo), "Greet", creator="bob")
        [(hook, text)] = [m for m in self.sent if "longer than this" in m[1]]
        self.assertEqual(hook, ADA_HOOK)
        self.assertRegex(text, r"^A Sandbox took longer than this to start \(seconds\): 1 s · https://host\.test/#/tasks/")

    def test_these_rules_are_the_owners_and_not_the_admins(self):
        mine = {r["id"] for r in self.alerts.rules("ada")}
        self.assertTrue({"sandbox_failed", "sandbox_lost", "task_sandbox_slow"} <= mine)
        self.assertFalse({"sandbox_failed", "sandbox_lost", "task_sandbox_slow"} & {r["id"] for r in self.alerts.rules()})

    def test_an_owner_hears_that_their_task_finished_and_that_its_pull_request_merged_with_no_content(self):
        self.alerts.set_rule("task_finished", "ada", enabled=True)
        self.alerts.set_rule("pr_ended", "ada", enabled=True)
        service = self.host()
        task_id = service.submit(str(self.repo), "Fix the secret payroll bug", creator="ada")
        pr = self.github.pull_requests[-1]
        self.github.states[(pr["repo"], pr["branch"])] = "merged"
        service.poll_pull_requests(service.log.span(task_id)[1] + 1)
        self.assertEqual([h for h, _ in self.sent], [ADA_HOOK, ADA_HOOK])
        self.assertEqual(self.sent[0][1], f"A Task finished or failed: pull request opened · https://host.test/#/tasks/{task_id}")
        self.assertEqual(self.sent[1][1], f"A pull request was merged or closed: merged clean · https://host.test/#/tasks/{task_id}")
        for text in (t for _, t in self.sent):
            for hidden in ("payroll", "greeting", str(self.repo), "ada@"):
                self.assertNotIn(hidden, text)

    def test_nothing_is_sent_to_someone_who_did_not_ask_and_the_probe_counts_tasks_at_work(self):
        service = self.host()
        service.submit(str(self.repo), "Greet", creator="ada")
        self.assertEqual(self.sent, [])
        probe = service.probe(time.time())
        self.assertEqual((probe["running"], probe["tasks"], 0 <= probe["storage"] < 1), (0, [], True))  # it has finished


class WebAlertsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    start, ask, introduce = (getattr(test_web.WebTest, n) for n in ("start", "ask", "introduce"))
    ADA, BOB = "alice@example.test", "bob@example.test"

    def host(self):
        self.sent = []
        service = self.start()
        service.alerts = Alerts(self.tmp / "events.db", None, None, ADMIN_HOOK, "https://host.test",
                                send=lambda hook, text: self.sent.append((hook, text)), sync=True)
        self.server.people.admins.add(self.ADA)

    def test_an_admin_edits_the_hosts_rules_and_an_owner_only_their_own(self):
        self.host()
        status, out, _ = self.ask("GET", "/api/alerts", user=self.ADA)
        self.assertEqual((status, {r["audience"] for r in out["rules"]}, {r["audience"] for r in out["host"]["rules"]}),
                         (200, {"owner"}, {"admin"}))
        out = self.ask("GET", "/api/alerts", user=self.BOB)[1]
        self.assertIsNone(out["host"])  # not even told there is one
        self.assertEqual(self.ask("POST", "/api/alerts/rule", {"id": "integration_success", "level": 0.5}, user=self.BOB)[0], 404)
        status, out, _ = self.ask("POST", "/api/alerts/rule", {"id": "integration_success", "level": 0.5, "window": 600}, user=self.ADA)
        rule = next(r for r in out["host"]["rules"] if r["id"] == "integration_success")
        self.assertEqual((status, rule["level"], rule["window"]), (200, 0.5, 600))
        status, out, _ = self.ask("POST", "/api/alerts/rule", {"id": "task_cost", "enabled": True, "level": 2}, user=self.BOB)
        self.assertEqual((status, next(r for r in out["rules"] if r["id"] == "task_cost")["enabled"]), (200, True))
        self.assertEqual(self.ask("POST", "/api/alerts/rule", {"id": "task_cost", "level": "lots"}, user=self.BOB)[0], 400)
        self.assertEqual(self.ask("POST", "/api/alerts/rule", {"id": "nope"}, user=self.BOB)[0], 400)

    def test_a_person_keeps_a_hook_and_tests_it_and_only_an_admin_tests_the_hosts(self):
        self.host()
        self.assertEqual(self.ask("POST", "/api/alerts/hook", {"hook": "https://evil.test/x"}, user=self.BOB)[0], 400)
        self.assertEqual(self.ask("POST", "/api/alerts/test", {}, user=self.BOB)[0], 400)  # none set yet
        out = self.ask("POST", "/api/alerts/hook", {"hook": ADA_HOOK}, user=self.BOB)[1]
        self.assertTrue(out["hook"])
        self.assertNotIn("adasecret", json.dumps(self.ask("GET", "/api/alerts", user=self.BOB)[1]))  # never handed back
        self.assertEqual(self.ask("POST", "/api/alerts/test", {}, user=self.BOB)[0], 200)
        self.assertEqual(self.sent[-1][0], ADA_HOOK)
        self.assertEqual(self.ask("POST", "/api/alerts/test", {"host": True}, user=self.BOB)[0], 404)
        self.assertEqual(self.ask("POST", "/api/alerts/test", {"host": True}, user=self.ADA)[0], 200)
        self.assertEqual(self.sent[-1][0], ADMIN_HOOK)


class SlackTest(unittest.TestCase):
    def test_only_slack_incoming_webhooks_are_posted_to(self):
        for hook in ("https://127.0.0.1/services/T/B/x", "https://hooks.slack.com.evil.test/services/T/B/x", "file:///etc/passwd"):
            with self.assertRaises(ValueError):
                alerts.post(hook, "hi")


if __name__ == "__main__":
    unittest.main()
