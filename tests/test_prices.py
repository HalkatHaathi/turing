"""The price list, estimated cost, and what a Task's figures say."""
import tempfile
import unittest
from pathlib import Path

from cloud_agent import insights
from cloud_agent.fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from cloud_agent.insights import Insights
from cloud_agent.prices import STALE, Prices
from cloud_agent.service import TaskService

from . import test_task_service as base

LISTING = {"claude-x": {"input_cost_per_token": 3e-6, "output_cost_per_token": 15e-6, "cache_read_input_token_cost": 3e-7},
           "plain": {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6}, "broken": {"input_cost_per_token": "free"}}
USED = {"input": 1_000_000, "output": 100_000, "cached": 400_000}


class Clock:
    now = 1_700_000_000.0

    def __call__(self):
        return self.now


class PricesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock, self.fetched = Clock(), []
        self.prices = Prices(Path(tmp.name) / "db", fetch=self.fetch, clock=self.clock)

    def fetch(self):
        self.fetched.append(1)
        if self.broken:
            raise OSError("away")
        return LISTING
    broken = False

    def test_a_listed_model_is_priced_per_million_and_the_cost_is_an_estimate(self):
        self.prices.ensure("anthropic/claude-x")  # a router's maker before a slash is not part of the name
        price = self.prices.price("ada", "anthropic/claude-x")
        self.assertEqual((price["input"], price["output"], price["cached"], price["source"], price["date"]),
                         (3, 15, 0.3, "list", self.clock.now))
        # 600k uncached at 3, 400k cached at 0.3, 100k out at 15: 1.8 + 0.12 + 1.5
        self.assertEqual(self.prices.cost("ada", "anthropic/claude-x", USED),
                         {"usd": 3.42, "estimated": True, "price_date": self.clock.now, "source": "list"})

    def test_without_a_cache_price_cached_tokens_cost_the_input_price(self):
        self.prices.ensure("plain")
        self.assertEqual(self.prices.cost("ada", "plain", USED)["usd"], 1.2)

    def test_an_unknown_model_has_no_price_and_is_not_asked_for_again_at_once(self):
        for model in ("nothing", "broken"):
            self.prices.ensure(model)
            self.assertIsNone(self.prices.cost("ada", model, USED))
        self.assertEqual(len(self.fetched), 2)
        self.prices.ensure("nothing")
        self.assertEqual(len(self.fetched), 2)  # looked up this week: nothing new to learn

    def test_a_list_that_cannot_be_fetched_leaves_no_price_and_is_retried_in_an_hour(self):
        self.broken = True
        self.prices.ensure("claude-x")
        self.prices.ensure("claude-x")
        self.assertEqual((len(self.fetched), self.prices.price("ada", "claude-x")), (1, None))
        self.broken = False
        self.clock.now += 3601
        self.prices.ensure("claude-x")
        self.assertEqual(self.prices.price("ada", "claude-x")["input"], 3)

    def test_the_list_is_fetched_again_after_a_week(self):
        self.prices.ensure("plain")
        self.clock.now += STALE + 1
        self.prices.ensure("plain")
        self.assertEqual(len(self.fetched), 2)

    def test_a_person_can_set_their_own_price_for_themselves_only(self):
        self.prices.ensure("plain")
        self.prices.set("ada", "plain", 10, 20)
        self.assertEqual((self.prices.price("ada", "plain")["input"], self.prices.price("ada", "plain")["source"]), (10, "yours"))
        self.assertEqual(self.prices.price("bob", "plain")["input"], 1)
        self.prices.clear("ada", "plain")
        self.assertEqual(self.prices.price("ada", "plain")["source"], "list")
        for bad in ((-1, 2), ("1", 2), (None, 2)):
            with self.assertRaises(ValueError):
                self.prices.set("ada", "plain", *bad)


class Providers:
    """A person's one Provider, whose model is the one priced."""
    def names(self, person):
        return [{"name": "mine", "model": "claude-x"}]

    def build(self, person, name):
        return ScriptedProvider([base.NO_TESTS, {**base.say("Done."), "usage": {"input": 1000, "output": 200, "cached": 400}}])


class FiguresTest(unittest.TestCase):
    setUp_repo, run_task = base.TaskServiceTest.setUp, base.TaskServiceTest.run_task
    service = base.TaskServiceTest.service

    def setUp(self):
        self.setUp_repo()
        self.store = Insights()
        insights.use(self.store)
        self.addCleanup(insights.use, None)

    def test_a_task_reports_its_figures_and_an_estimated_cost(self):
        prices = Prices(self.tmp / "events.db", fetch=lambda: LISTING)
        prices.ensure("claude-x")
        service = TaskService(self.tmp / "events.db", None, LocalSandbox, RecordingGitHub(), providers=Providers(), prices=prices)
        task_id = service.submit(str(self.repo), "Greet", creator="ada", provider="mine")
        figures = service.figures(task_id)
        self.assertEqual(figures["tokens"]["input"], 1000)
        self.assertEqual((figures["steps"], figures["cache_hit"], figures["model"]), (2, 0.4, "claude-x"))
        self.assertEqual(figures["cost"]["usd"], round((600 * 3 + 400 * 0.3 + 200 * 15) / 1e6, 6))
        self.assertTrue(figures["cost"]["estimated"])
        self.assertEqual(figures["tool_errors"], 0)

    def test_without_a_price_there_are_tokens_and_no_cost(self):
        service = TaskService(self.tmp / "events.db", None, LocalSandbox, RecordingGitHub(), providers=Providers(),
                              prices=Prices(self.tmp / "events.db", fetch=lambda: {}))
        task_id = service.submit(str(self.repo), "Greet", creator="ada", provider="mine")
        figures = service.figures(task_id)
        self.assertEqual((figures["tokens"]["output"], figures["cost"]), (200, None))

    def test_tokens_are_counted_by_model_in_the_insights_without_a_person(self):
        service, task_id = self.run_task({**base.say("Done."), "usage": {"input": 500, "output": 50}})
        rows = {r["operation"]: r for r in self.store.read(0, integration="model")}
        self.assertEqual({k: v["amount"] for k, v in rows.items()}, {"input": 500, "output": 50})
        self.assertEqual({r["who"] for r in rows.values()}, {""})
