"""Long Tasks: the repository's own agent notes are read, and older steps are summarised as the context fills."""
import subprocess
import unittest
from unittest import mock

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

    def test_older_steps_are_summarised_when_the_context_fills(self):
        steps = [base.call("run_command", command=f"echo step{i}") for i in range(12)]
        with mock.patch.object(loop, "CONTEXT_CHARS", 1500), mock.patch.object(loop, "KEEP_REPLIES", 3):
            service, task_id = self.run_task(*steps, base.say("done"))
        self.assertEqual(service.task(task_id)["status"], "no_changes")
        self.assertGreaterEqual(self.provider.summaries, 2)  # more than once: a summary is summarised in turn
        last = [m for m in self.provider.seen if SUMMARISE not in m[-1].get("text", "")][-1]
        self.assertTrue(paired(last))
        self.assertEqual(last[1]["text"], "Greet the world")  # the request itself is never summarised away
        self.assertIn("SUMMARY", last[2]["text"])
        self.assertLess(len([m for m in last if m["role"] == "tool"]), 12)
        self.assertEqual(last[-1]["role"], "tool")  # the newest steps are still there in full

    def test_nothing_is_summarised_while_the_context_is_small(self):
        service, task_id = self.run_task(base.call("run_command", command="echo hi"), base.say("done"))
        self.assertEqual(self.provider.summaries, 0)


if __name__ == "__main__":
    unittest.main()
