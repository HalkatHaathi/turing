"""Outdated and bulky content leaves what the model is sent, in batches, while the Event log keeps it all."""
import re
import unittest

from cloud_agent import pruning
from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService

from . import test_task_service as base
from .test_context import SUMMARISE, Recording, paired


def read(path="big.txt"):
    return base.call("read_file", path=path)


def run(command):
    return base.call("run_command", command=command)


def make(size, letter="a", path="big.txt"):
    return run(f"python3 -c \"open('{path}', 'w').write('{letter}' * {size})\"")


def printed(letter, size=9000):
    return run(f"python3 -c \"print('{letter}' * {size})\"")


class PruningTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, window, *replies):
        self.provider = Recording((base.call("declare_tests", command=""), *replies, base.say("done")))
        self.provider.window = window
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github)
        self.task_id = self.service.submit(str(self.repo), "Look at the files")

    def shown(self):
        """The tool outputs of the latest request that was not for a summary."""
        last = [m for m in self.provider.seen if SUMMARISE not in (m[-1].get("text") or "")][-1]
        self.assertTrue(paired(last))
        return [m["output"] for m in last if m["role"] == "tool"][1:]  # without declare_tests

    def logged(self):
        return [e["output"] for e in self.service.events(self.task_id) if e["type"] == "tool_result"][1:]

    def test_a_read_of_a_file_that_changed_becomes_one_line(self):
        for change in (make(10, "b"), base.call("write_file", path="big.txt", content="new")):
            self.setUp()
            self.start(20_000, make(10_000), read(), change, run("echo next"))
            outputs = self.shown()
            self.assertTrue(outputs[1].startswith("[this read worked and showed you big.txt."), outputs[1][:80])
            self.assertEqual(len(outputs[1].splitlines()), 1)
            self.assertEqual(self.logged()[1], "a" * 10_000)  # the log is not touched
            self.assertEqual(self.provider.summaries, 0)

    def test_a_read_that_failed_is_never_said_to_have_worked(self):
        self.start(20_000, read(), make(10_000), read(), make(10, "b"), run("echo next"))
        outputs = self.shown()
        self.assertTrue(outputs[0].startswith("error:"), outputs[0][:80])
        self.assertTrue(outputs[2].startswith("[this read worked"), outputs[2][:80])

    def test_a_read_of_an_unchanged_file_stays(self):
        self.start(20_000, make(10_000), read(), make(10, "b", "other.txt"), run("echo next"))
        self.assertEqual(self.shown()[1], "a" * 10_000)

    def test_a_little_outdated_text_is_left_so_that_the_cache_holds(self):
        self.start(128_000, make(10_000), read(), make(10, "b"), run("echo next"))
        self.assertEqual(self.shown()[1], "a" * 10_000)

    def test_compaction_removes_old_output_first_and_may_need_no_summary(self):
        def fetch():
            ref = next(found[1] for text in self.shown() if (found := re.search(r'ref "(out-\d+)"', text)))
            return base.call("fetch_output", ref=ref, start="0")

        # fetch runs when the model is asked, so it reads the placeholder it was shown
        self.start(12_000, printed("a"), printed("b"), run("echo one"), run("echo two"), printed("c"), fetch)
        self.assertEqual(self.provider.summaries, 0)
        outputs = self.shown()
        self.assertIn("characters left out to save room", outputs[0])
        self.assertIn("fetch_output", outputs[0])
        self.assertIn("c" * 9000, outputs[4])  # the newest are still whole
        self.assertIn("a" * 9000, self.logged()[5])  # what was left out can be fetched
        self.assertIn("a" * 9000, self.logged()[0])
        self.assertEqual(self.service.task(self.task_id)["tokens"]["compactions"], 1)

    def test_a_summary_is_still_made_when_removing_is_not_enough(self):
        self.start(8_000, *[printed(letter) for letter in "abcdef"])
        self.assertGreater(self.provider.summaries, 0)
        self.shown()

    def test_what_a_summary_stands_for_is_not_removed_again(self):
        calls = [{"id": "c", "name": "run_command", "input": {"command": "x"}},
                 {"id": "r", "name": "read_file", "input": {"path": "x.txt"}}]
        events = [{"type": "submitted", "repo": "me/app"},
                  {"type": "reply", "tool_calls": calls},
                  {"type": "tool_result", "id": "c", "output": "o" * 9000},
                  {"type": "tool_result", "id": "r", "output": "r" * 9000},
                  {"type": "checkpoint", "patch": "diff --git a/x.txt b/x.txt\n+new\n"},
                  *[{"type": "reply", "tool_calls": []}] * 3]
        self.assertIsNotNone(pruning.due(events, 1000))
        events.append({"type": "summary", "upto": 5, "text": ""})
        self.assertIsNone(pruning.due(events, 1000))
        self.assertIsNone(pruning.for_compaction("t", None, events))  # no log: nothing may be saved

    def test_in_a_task_with_several_repositories_the_folder_is_part_of_the_path(self):
        def events(repo):
            call = {"id": "r", "name": "read_file", "input": {"path": "app/x.txt"}}
            patch = "diff --git a/x.txt b/x.txt\n+new\n"
            return [{"type": "submitted", "repo": "me/app", "attach": ["me/lib"]},
                    {"type": "reply", "tool_calls": [call]},
                    {"type": "tool_result", "id": "r", "output": "old"},
                    {"type": "checkpoint", "patch": patch, **repo},
                    {"type": "pruned", "upto": 5, "compact": False, "images_before": 0, "refs": {}}]

        for primary in ({}, {"repo": "me/app"}):
            self.assertIn(2, pruning.replacements(events(primary)))
        self.assertNotIn(2, pruning.replacements(events({"repo": "me/lib"})))  # the same name, another folder


if __name__ == "__main__":
    unittest.main()
