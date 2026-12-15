"""The agent's browser: tools, screenshots or page text by what the model can see, and the creator watching or taking over."""
import threading
import unittest

from cloud_agent.fakes import LocalSandbox
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_steering as steering
from . import test_task_service as base
from . import test_web


def browse(name, **input):
    return base.call(f"browser_{name}", **input)


class Seeing(steering.Gated):
    images = True


class BrowserTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    until = steering.SteeringTest.until
    ask, introduce = test_web.WebTest.ask, test_web.WebTest.introduce

    def start(self, replies, at=99, provider=Seeing):
        replies = [replies[0], base.call("load_tools", group="browser"), *replies[1:]]  # the browser is loaded on request
        self.provider = provider(replies, at=at + 1 if at < 99 else at)
        self.addCleanup(self.provider.release.set)
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github, keep=True)
        self.task_id = self.service.submit(str(self.repo), "Look", wait=False, creator="alice@example.test")
        return self.service, self.task_id

    def results(self):
        return [e for e in self.service.events(self.task_id) if e["type"] == "tool_result"][2:]

    def test_the_agent_opens_clicks_types_and_takes_a_screenshot(self):
        service, task_id = self.start([base.NO_TESTS, browse("open", url="http://example.test/"),
                                       browse("click", x="10", y="20"), browse("type", text="hi"),
                                       browse("screenshot"), base.say("done")])
        self.until(service, task_id, "no_changes")
        outputs = [r["output"] for r in self.results()]
        self.assertIn("http://example.test/", outputs[0])
        self.assertIn('"x": "10"', outputs[1])
        self.assertIn('"text": "hi"', outputs[2])
        shot = self.results()[3]
        self.assertTrue(shot["image"])  # a model that sees gets the picture
        last = self.provider.seen[-1]
        self.assertTrue([m for m in last if m["role"] == "tool" and m.get("image")])

    def test_a_model_without_image_support_gets_the_page_text(self):
        class Blind(steering.Gated):
            images = False
        service, task_id = self.start([base.NO_TESTS, browse("screenshot"), base.say("done")], provider=Blind)
        self.until(service, task_id, "no_changes")
        [shot] = self.results()
        self.assertNotIn("image", shot)
        self.assertIn("Page text: hello from the page", shot["output"])

    def test_old_screenshots_are_dropped_in_batches(self):
        service, task_id = self.start([base.NO_TESTS, *[browse("screenshot")] * 25, base.say("done")])
        self.until(service, task_id, "no_changes")
        counts = [sum(bool(m.get("image")) for m in seen) for seen in self.provider.seen]
        self.assertLessEqual(max(counts), 20)
        self.assertGreaterEqual(counts[7], 5)  # not dropped one at a time, which would lose the cache every step
        self.assertLess(sum(e["type"] == "pruned" for e in service.events(task_id)), 4)  # 25 pictures, a few prunings

    def test_the_creator_takes_over_and_hands_back(self):
        service, task_id = self.start([base.NO_TESTS, browse("open", url="http://a.test/"), browse("click", x="1", y="1"),
                                       browse("click", x="2", y="2"), base.say("done")], at=2)
        self.assertTrue(self.provider.entered.wait(30))
        service.take_over(task_id, True)
        self.assertEqual(service.task(task_id)["browser"], "person")
        self.provider.release.set()
        self.until(service, task_id, "no_changes")
        refused = [r["output"] for r in self.results()[1:]]
        self.assertTrue(all(o.startswith("not run: the person has taken over") for o in refused), refused)

        service, task_id = self.start([base.NO_TESTS, browse("open", url="http://a.test/"), browse("click", x="1", y="1"),
                                       base.say("done")], at=2)
        self.assertTrue(self.provider.entered.wait(30))
        service.take_over(task_id, True)
        service.take_over(task_id, False)
        self.provider.release.set()
        self.until(service, task_id, "no_changes")
        self.assertIn('"x": "1"', self.results()[1]["output"])

    def test_the_creator_watches_through_the_host_and_nobody_else(self):
        service, task_id = self.start([base.NO_TESTS, browse("open", url="http://a.test/"), base.say("done")])
        self.until(service, task_id, "no_changes")
        self.server = make_server(service, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.introduce()
        _, one, _ = self.ask("GET", f"/api/tasks/{task_id}")
        self.assertEqual((one["watch"], one["browser"]), (True, "agent"))
        self.assertFalse(self.ask("GET", f"/api/tasks/{task_id}", user="bob@example.test")[1]["watch"])
        status, _, response = self.ask("GET", f"/browser/{task_id}/")
        self.assertEqual(status, 302)  # to the viewer, with the password only the Host knows
        self.assertIn(f"/browser/{task_id}/vnc.html", response.getheader("Location"))
        self.assertIn("password=", response.getheader("Location"))
        self.assertEqual(self.ask("GET", f"/browser/{task_id}/", user="bob@example.test")[0], 403)
        self.assertEqual(self.ask("GET", f"/browser/{task_id}/vnc.html")[0], 200)
        _, events, _ = self.ask("GET", f"/api/tasks/{task_id}/events?after=0")
        self.assertFalse([e for e in events if "image" in e])  # a screenshot is not for everyone who can watch
        self.assertNotIn("view_only", response.getheader("Location"))  # nobody else drives the browser of a Task at rest
        self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/browser", {"control": "person"},
                                  user="bob@example.test")[0], 403)


if __name__ == "__main__":
    unittest.main()
