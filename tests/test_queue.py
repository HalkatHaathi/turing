"""Tasks beyond the limit wait their turn, through the Task service."""
import threading
import time
import unittest

from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService

from . import test_task_service as base


class GatedProvider:
    """Every Task stays in its model call until the test lets it go; notes how many were in one at once."""

    def __init__(self):
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.inside = self.peak = 0
        self.seen = set()

    def complete(self, messages, tools):
        with self.lock:
            asked = str(messages[1]) in self.seen
            self.seen.add(str(messages[1]))
        if asked:
            return base.say("done")
        with self.lock:
            self.inside += 1
            self.peak = max(self.peak, self.inside)
        self.release.wait(30)
        with self.lock:
            self.inside -= 1
        return base.NO_TESTS


class QueueTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def queue(self, limit, count):
        provider = GatedProvider()
        self.addCleanup(provider.release.set)
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github, max_running=limit)
        ids = [service.submit(str(self.repo), f"Task {i}", wait=False) for i in range(count)]
        return service, provider, ids

    def until(self, condition):
        deadline = time.monotonic() + 20
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.05)

    def test_only_as_many_tasks_run_at_once_as_allowed_and_the_rest_queue(self):
        service, provider, ids = self.queue(limit=2, count=4)
        self.until(lambda: provider.inside == 2)
        self.assertEqual(sorted(service.task(t)["status"] for t in ids), ["queued", "queued", "running", "running"])
        provider.release.set()
        self.until(lambda: all(service.task(t)["status"] == "no_changes" for t in ids))
        self.assertEqual(provider.peak, 2)

    def test_three_run_at_once_unless_told_otherwise(self):
        provider = GatedProvider()
        self.addCleanup(provider.release.set)
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        ids = [service.submit(str(self.repo), f"Task {i}", wait=False) for i in range(5)]
        self.until(lambda: provider.inside == 3)
        time.sleep(0.5)
        self.assertEqual(provider.inside, 3)
        provider.release.set()
        self.until(lambda: all(service.task(t)["status"] == "no_changes" for t in ids))


if __name__ == "__main__":
    unittest.main()
