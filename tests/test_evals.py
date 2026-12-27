"""Replay of recorded Tasks, and the config a Task records for comparing runs."""
import unittest

from cloud_agent import loop
from cloud_agent.evals import replay
from cloud_agent.events import EventLog
from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService

from . import test_task_service as base


class EvalsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def run_task(self):
        provider = base.ScriptedProvider([base.call("declare_tests", command=""), base.say("done")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        return service, service.submit(str(self.repo), "Say hello")

    def test_a_task_records_its_config_once(self):
        service, task_id = self.run_task()
        configs = [e for e in service.events(task_id) if e["type"] == "config"]
        self.assertEqual(len(configs), 1)
        self.assertEqual(configs[0]["prompt_hash"], loop.config(None)["prompt_hash"])

    def test_replay_of_unchanged_code_matches_what_was_sent(self):
        service, task_id = self.run_task()
        rows, skipped = replay.compare(EventLog(self.tmp / "events.db"))
        self.assertEqual(skipped, [])
        self.assertTrue(rows[task_id])
        self.assertEqual(replay.growth(rows), 0)

    def test_a_longer_prompt_shows_as_growth(self):
        _, task_id = self.run_task()
        rows, _ = replay.compare(EventLog(self.tmp / "events.db"))
        old, loop.INSTRUCTIONS = loop.INSTRUCTIONS, loop.INSTRUCTIONS + "x" * 2000
        self.addCleanup(setattr, loop, "INSTRUCTIONS", old)
        rows, _ = replay.compare(EventLog(self.tmp / "events.db"))
        self.assertGreater(replay.growth(rows), 0.5)
