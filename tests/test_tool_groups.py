"""Only core tools are offered at first; a group such as the browser is added when the agent asks for it."""
import unittest

from cloud_agent import loop
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base

LOAD = base.call("load_tools", group="browser")
OPEN = base.call("browser_open", url="http://a.test/")


class Offering(ScriptedProvider):
    def __init__(self, replies):
        super().__init__(replies)
        self.offered = []

    def complete(self, messages, tools):
        self.offered.append({t["name"] for t in tools})
        return super().complete(messages, tools)


class ToolGroupsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies, **submit):
        self.provider = Offering(replies)
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        task_id = self.service.submit(str(self.repo), "Look", **submit)
        return task_id, [e["output"] for e in self.service.events(task_id) if e["type"] == "tool_result"]

    def test_the_browser_is_offered_only_after_it_is_loaded(self):
        _, results = self.start(base.NO_TESTS, LOAD, base.say("done"))
        before, _, after = self.provider.offered
        self.assertIn("load_tools", before)
        self.assertFalse({n for n in before if n.startswith("browser_")})
        self.assertIn("browser_open", after)
        self.assertTrue(results[1].startswith("loaded: browser_open"))

    def test_a_tool_that_is_not_loaded_says_how_to_load_it(self):
        _, results = self.start(base.NO_TESTS, OPEN, base.say("done"))
        self.assertIn('load_tools with group "browser"', results[1])

    def test_an_unknown_group_is_refused_and_loads_nothing(self):
        _, results = self.start(base.NO_TESTS, base.call("load_tools", group="nope"), base.say("done"))
        self.assertTrue(results[1].startswith("error: there is no group"), results[1])
        self.assertNotIn("browser_open", self.provider.offered[-1])

    def test_a_loaded_group_stays_after_the_work_is_resumed(self):
        task_id, _ = self.start(base.NO_TESTS, LOAD, loop.NeedsPerson("no balance"))
        self.assertEqual(self.service.task(task_id)["status"], "paused")
        self.provider.replies = iter([base.say("done")])
        self.service.resume(task_id)
        self.assertIn("browser_open", self.provider.offered[-1])

    def test_a_group_is_still_loaded_once_its_request_is_summarised_away(self):
        events = [{"type": "submitted", "repo": "me/app"},
                  {"type": "reply", "tool_calls": [{"id": "l", "name": "load_tools", "input": {"group": "browser"}}]},
                  {"type": "summary", "upto": 5, "text": "earlier work"}]
        self.assertEqual(loop.loaded(events), {"browser"})
        self.assertIn("browser_open", {t["name"] for t in loop.tools_for(events)})

    def test_a_question_keeps_its_read_only_limits_with_or_without_the_browser(self):
        self.start(LOAD, base.say("answer"), ask=True)
        before, after = self.provider.offered
        self.assertNotIn("write_file", before | after)
        self.assertIn("load_tools", before)
        self.assertNotIn("browser_open", before)
        self.assertIn("browser_open", after)


if __name__ == "__main__":
    unittest.main()
