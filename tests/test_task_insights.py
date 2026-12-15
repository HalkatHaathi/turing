"""Task insights: the Owner's figures for one Task, and nobody else's."""
import unittest

from . import test_invites as inv
from . import test_task_service as base
from . import test_web


class TaskInsightsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    start, ask, introduce, submit, until = (getattr(test_web.WebTest, n) for n in ("start", "ask", "introduce", "submit", "until"))

    def test_the_owner_sees_the_figures_and_no_one_else_does(self):
        self.start(test_web.WRITE, base.say("done"))
        task_id = self.submit(inv.ALICE)
        self.until(task_id, "pull_request_opened")
        status, figures, _ = self.ask("GET", f"/api/tasks/{task_id}/insights", user=inv.ALICE)
        self.assertEqual(status, 200)
        self.assertEqual((figures["outcome"], figures["tool_errors"], figures["steps"] > 0), ("open", 0, True))
        self.assertEqual(set(figures), {"tokens", "cache_hit", "steps", "seconds", "tool_calls", "tool_errors", "approvals",
                                        "outcome", "model", "cost", "failures"})
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}/insights", user=inv.BOB)[0], 404)  # invited to watch
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}/insights", user=inv.CAROL)[0], 404)  # not invited
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}/insights", user=None)[0], 401)


if __name__ == "__main__":
    unittest.main()
