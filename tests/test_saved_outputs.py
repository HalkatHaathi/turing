"""Long output is cut in what the model sees, kept whole on the Host, and can be fetched in parts."""
import os
import re
import subprocess
import sqlite3
import time
import unittest
from unittest import mock

from cloud_agent import loop
from cloud_agent.events import EventLog
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base

LONG = "python3 -c \"print('a' * 20000 + 'MIDDLE' + 'b' * 20000 + 'END')\""


class SavedOutputsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    outputs = base.TaskServiceTest.outputs

    def start(self, *replies, **submit):
        self.provider = ScriptedProvider(replies)
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        return self.service.submit(str(self.repo), "Read the log", **submit)

    def ref(self, task_id):
        results = [e["output"] for e in self.service.events(task_id) if e["type"] == "tool_result"]
        return next(found[1] for text in results if (found := re.search(r'ref "(out-\d+)"', text)))

    def fetch(self, start, ref=None):
        """A reply that fetches from the ref the latest Task was told, or from the given one."""
        return lambda: base.call("fetch_output", ref=ref or self.ref(self.service.log.tasks()[-1]), start=start)

    def test_the_cut_part_can_be_fetched(self):
        task_id = self.start(base.NO_TESTS, base.call("run_command", command=LONG), self.fetch("19990"),
                             base.say("done"))
        shown, fetched = self.outputs(self.service, task_id)
        self.assertNotIn("MIDDLE", shown)
        self.assertLess(len(shown), loop.MAX_OUTPUT + 300)
        self.assertIn("fetch_output", shown)
        self.assertIn("MIDDLE", fetched)
        # a fetched part is itself within the limit, so it is never cut and saved again
        self.assertLessEqual(len(fetched), loop.MAX_OUTPUT)
        self.assertNotIn("[cut:", fetched)
        self.assertIn("more follows", fetched)

    def test_only_so_much_is_saved_and_the_agent_is_told(self):
        with mock.patch.object(loop, "MAX_SAVED", 30_000):
            task_id = self.start(base.NO_TESTS, base.call("run_command", command=LONG), self.fetch("29000"),
                                 base.say("done"))
        shown, fetched = self.outputs(self.service, task_id)
        self.assertIn("only the first 30000", shown)
        self.assertNotIn("END", fetched)
        self.assertNotIn("more follows", fetched)

    def test_another_tasks_output_and_nonsense_are_refused(self):
        first = self.start(base.NO_TESTS, base.call("run_command", command=LONG), base.say("done"))
        ref = self.ref(first)
        self.provider.replies = iter([base.NO_TESTS, self.fetch("0", ref), self.fetch("0", "out-999"),
                                      self.fetch("far", ref), base.say("done")])
        second = self.service.submit(str(self.repo), "Look")
        for output in self.outputs(self.service, second):
            self.assertTrue(output.startswith("error:"), output[:100])

    def test_it_can_still_be_fetched_after_resuming_and_by_a_question(self):
        # a question runs nothing, so its long output comes from a long file
        (self.repo / "long.txt").write_text("a" * 20000 + "MIDDLE" + "b" * 20000 + "END")
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "long"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        task_id = self.start(base.call("read_file", path="long.txt"), loop.NeedsPerson("no balance"), ask=True)
        self.assertEqual(self.service.task(task_id)["status"], "paused")
        self.provider.replies = iter([self.fetch("20000"), base.say("done")])
        self.service.resume(task_id)
        results = [e["output"] for e in self.service.events(task_id) if e["type"] == "tool_result"]
        self.assertIn("MIDDLE", results[-1])

    def kept(self, log):
        return [ref for ref in range(1, 20) if any(log.output(task, ref) for task in ("a", "b"))]

    def test_the_oldest_go_once_a_task_or_the_host_holds_too_much(self):
        noise = [os.urandom(3000).hex() for _ in range(6)]  # about 3,400 bytes each, compressed
        log = EventLog(self.tmp / "events.db", output_task_bytes=7_500, output_host_bytes=11_500)
        for text in noise[:3]:
            log.save_output("a", text)
        self.assertEqual(self.kept(log), [2, 3])  # the Task's own limit
        log.save_output("b", noise[3])
        log.save_output("b", noise[4])
        self.assertEqual(self.kept(log), [3, 4, 5])  # the Host's
        self.assertEqual(log.output("b", 4), noise[3])

    def test_a_number_is_never_given_to_a_second_output(self):
        log = EventLog(self.tmp / "events.db", output_task_bytes=10)
        first = log.save_output("a", os.urandom(100).hex())
        self.assertGreater(log.save_output("a", "short"), first)

    def test_they_are_stored_compressed(self):
        log = EventLog(self.tmp / "events.db")
        log.save_output("a", "the same line\n" * 10_000)
        [(size,)] = sqlite3.connect(self.tmp / "events.db").execute("SELECT length(data) FROM outputs")
        self.assertLess(size, 2_000)

    def test_a_task_left_alone_loses_its_outputs_and_the_agent_is_told(self):
        task_id = self.start(base.NO_TESTS, base.call("run_command", command=LONG), base.say("done"))
        ref = self.ref(task_id)
        number = int(ref.removeprefix("out-"))
        self.service.log.prune_outputs(now=time.time() + 29 * 86400)
        self.assertIsNotNone(self.service.log.output(task_id, number))
        self.service.log.prune_outputs(now=time.time() + 31 * 86400)
        self.assertIsNone(self.service.log.output(task_id, number))
        self.assertIn("removed to save space", loop._fetch(task_id, self.service.log, {"ref": ref, "start": "0"}))

    def test_output_that_is_not_text_is_saved_all_the_same(self):
        binary = "python3 -c \"import sys; sys.stdout.buffer.write(b'\\\\xff' * 25000)\""
        task_id = self.start(base.NO_TESTS, base.call("run_command", command=binary), self.fetch("0"),
                             base.say("done"))
        self.assertFalse(self.outputs(self.service, task_id)[1].startswith("error:"))


if __name__ == "__main__":
    unittest.main()
