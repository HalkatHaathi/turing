"""Long Tasks: the repository's own agent notes are read, and older steps are summarised as the context fills."""
import subprocess
import unittest

from cloud_agent import loop
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base

SUMMARISE = "Summarise"


class Recording(ScriptedProvider):
    """Answers a request to summarise by itself and keeps every history it was shown."""

    def __init__(self, replies):
        super().__init__(replies)
        self.seen, self.summaries = [], 0

    def complete(self, messages, tools):
        self.seen.append(messages)
        if SUMMARISE in messages[-1]["text"] if messages[-1]["role"] == "user" else False:
            self.summaries += 1
            return base.say(f"SUMMARY {self.summaries}: the work so far")
        return super().complete(messages, tools)


def paired(messages):
    """Every tool call has its answer, right after its assistant message."""
    for i, m in enumerate(messages):
        if m["role"] == "assistant":
            wanted = [c["id"] for c in m.get("tool_calls", [])]
            got = [x["id"] for x in messages[i + 1:i + 1 + len(wanted)] if x["role"] == "tool"]
            if wanted != got:
                return False
    return True


class ContextTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def run_task(self, *replies):
        self.provider = Recording((base.NO_TESTS, *replies))
        service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        return service, service.submit(str(self.repo), "Greet the world")

    def commit(self, name, text):
        (self.repo / name).write_text(text)
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", name]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def test_the_repositorys_agent_notes_are_read_but_do_not_outrank_the_rules(self):
        self.commit("AGENTS.md", "Run make check before finishing.\n")
        self.commit("CLAUDE.md", "Use tabs.\n")
        self.run_task(base.say("done"))
        system = self.provider.seen[0][0]["text"]
        self.assertIn("Run make check before finishing.", system)
        self.assertIn("Use tabs.", system)
        self.assertIn("do not override", system)
        self.assertTrue(system.startswith(loop.INSTRUCTIONS))

    def test_without_notes_the_instructions_are_as_they_were(self):
        self.run_task(base.say("done"))
        self.assertEqual(self.provider.seen[0][0]["text"], loop.INSTRUCTIONS)

    def run_small(self, window, *replies, message=None):
        """A Task whose Provider has a very small context window."""
        self.provider = Recording((base.NO_TESTS, *replies))
        self.provider.window = window
        service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        return service, service.submit(str(self.repo), "Greet the world")

    def steps(self, count=12):
        return [base.call("run_command", command=f"echo step{i} {'x' * 200}") for i in range(count)]

    def last_asked(self):
        return [m for m in self.provider.seen if SUMMARISE not in (m[-1].get("text") or "")][-1]

    def test_older_steps_are_summarised_when_the_window_fills(self):
        service, task_id = self.run_small(3200, *self.steps(), base.say("done"))
        self.assertEqual(service.task(task_id)["status"], "no_changes")
        self.assertGreaterEqual(self.provider.summaries, 2)
        last = self.last_asked()
        self.assertTrue(paired(last))
        self.assertEqual(last[1]["text"], "Greet the world")
        self.assertIn("SUMMARY", last[2]["text"])
        self.assertLess(len([m for m in last if m["role"] == "tool"]), 12)
        self.assertEqual(last[-1]["role"], "tool")
        # each later summary is made from the one before it, not from the whole history again
        asked = [m for m in self.provider.seen if SUMMARISE in (m[-1].get("text") or "")]
        self.assertTrue(any("SUMMARY 1" in (m.get("text") or "") for m in asked[1]))
        self.assertFalse(any("step0" in str(m) for m in asked[1]))
        # compaction aims well below where it starts, so it does not happen at every step
        self.assertLess(self.provider.summaries, 8)
        compactions = [e for e in service.events(task_id) if e["type"] == "summary"]
        self.assertTrue(all(e["after"] < e["before"] for e in compactions), compactions)
        self.assertEqual(service.task(task_id)["tokens"]["compactions"], self.provider.summaries)

    def test_a_lower_starting_point_compacts_sooner(self):
        counts = []
        for share in (0.5, 0.2):
            self.setUp()
            self.provider = Recording((base.NO_TESTS, *self.steps(4), base.say("done")))
            self.provider.window, self.provider.compact_at = 6000, share
            TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github).submit(
                str(self.repo), "Greet the world")
            counts.append(self.provider.summaries)
        self.assertEqual(counts[0], 0)
        self.assertGreater(counts[1], 0)

    def test_the_providers_reported_usage_decides_the_size(self):
        full = {**self.steps(1)[0], "usage": {"input": 90_000, "output": 10}}
        service, task_id = self.run_small(128_000, full, *self.steps(2), base.say("done"))
        self.assertGreater(self.provider.summaries, 0)  # the text alone is far below the starting point
        tokens = service.task(task_id)["tokens"]
        self.assertEqual((tokens["input"], tokens["output"], tokens["window"]), (90_000, 10, 128_000))

    def test_the_persons_messages_stay_word_for_word(self):
        def say_something():
            service = self.service
            service.message(service.log.tasks()[0], "Use British spelling, exactly this")
            return base.call("run_command", command="echo told")

        self.provider = Recording((base.NO_TESTS, say_something, *self.steps(), base.say("done")))
        self.provider.window = 1600
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        self.service.submit(str(self.repo), "Greet the world")
        self.assertGreater(self.provider.summaries, 0)
        told = [m for m in self.last_asked() if "exactly this" in (m.get("text") or "") and m["role"] == "user"]
        self.assertEqual(len(told), 1)

    def test_a_failed_summary_leaves_the_history_and_is_tried_again(self):
        class Failing(Recording):
            def complete(self, messages, tools):
                if SUMMARISE in (messages[-1].get("text") or "") and not self.summaries:
                    self.summaries += 1
                    raise RuntimeError("busy")
                return super().complete(messages, tools)

        self.provider = Failing((base.NO_TESTS, *self.steps(), base.say("done")))
        self.provider.window = 1600
        service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet the world")
        self.assertEqual(service.task(task_id)["status"], "no_changes")
        self.assertTrue([e for e in service.events(task_id) if e["type"] == "summary"])

    def test_a_task_resumes_after_a_compaction(self):
        service, task_id = self.run_small(1600, *self.steps(), loop.NeedsPerson("no balance"))
        self.assertEqual(service.task(task_id)["status"], "paused")
        before = self.provider.summaries
        self.assertGreater(before, 0)
        self.provider.replies = iter([base.say("done")])
        service.resume(task_id)
        self.assertEqual(service.task(task_id)["status"], "no_changes")
        last = self.last_asked()
        self.assertTrue(paired(last))
        self.assertTrue(any("SUMMARY" in (m.get("text") or "") for m in last))

    def test_a_summary_is_asked_for_with_the_same_tools_so_the_cache_still_fits(self):
        class Tools(Recording):
            offered = []

            def complete(self, messages, tools):
                self.offered.append([t["name"] for t in tools])
                return super().complete(messages, tools)

        self.provider = Tools((*self.steps(), base.say("answer")))
        self.provider.window = 1600
        service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        service.submit(str(self.repo), "What is here?", ask=True)
        self.assertGreater(self.provider.summaries, 0)
        self.assertEqual(len({tuple(names) for names in self.provider.offered}), 1)

    def test_nothing_is_summarised_while_the_context_is_small(self):
        service, task_id = self.run_task(base.call("run_command", command="echo hi"), base.say("done"))
        self.assertEqual(self.provider.summaries, 0)

if __name__ == "__main__":
    unittest.main()
