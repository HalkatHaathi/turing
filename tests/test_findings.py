"""Findings: offered with evidence, checked by the Host, approved by a person, then used by later Tasks."""
import subprocess
import threading
import unittest

from cloud_agent import loop
from cloud_agent.context import Context
from cloud_agent.risky import RiskyList
from cloud_agent.fakes import HashEmbedder, LocalSandbox, MemoryIndex
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base
from . import test_web
from .test_context_items import Seeing

ALICE, BOB, BOSS = "alice@example.test", "bob@example.test", "boss@example.test"
LINE = "TIMEOUT_SECONDS = 45  # the payment gateway drops slower calls"


def finding(**args):
    return base.call("record_finding", **args)


class FindingsTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, *replies):
        self.context = Context(self.tmp / "events.db", HashEmbedder(), MemoryIndex(), owner=BOSS)
        self.provider = Seeing([base.NO_TESTS, *replies])
        self.service = TaskService(self.tmp / "events.db", self.provider, LocalSandbox, self.github, context=self.context,
                                   risky=RiskyList(self.tmp / "events.db"))
        self.commit(f"import os\n\n{LINE}\nRETRIES = 3\n")

    def commit(self, content):
        (self.repo / "settings.py").write_text(content)
        for args in (["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "settings"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def results(self, task_id):
        return [e["output"] for e in self.service.events(task_id) if e["type"] == "tool_result"][1:]

    def run_task(self, *calls, request="Look at the payment settings"):
        self.start(*calls, base.say("done"))
        task_id = self.service.submit(str(self.repo), request, creator=ALICE)
        return task_id

    def test_a_file_quote_is_checked_and_the_finding_is_offered_with_the_files_hash(self):
        task_id = self.run_task(finding(claim="Payment calls time out after 45 seconds", evidence="file",
                                        path="settings.py", quote="TIMEOUT_SECONDS = 45   # the payment gateway\n drops slower calls"))
        self.assertIn("is offered for a person to approve. The Host checked", self.results(task_id)[0])
        [found] = self.context.findings(str(self.repo))
        self.assertEqual((found["state"], found["checked"], found["file_rel"], found["offered_by"]),
                         ("offered", True, "settings.py", ALICE))
        self.assertEqual(len(found["file_hash"]), 64)
        self.assertTrue([e for e in self.service.events(task_id) if e["type"] == "finding_offered"])

    def test_evidence_that_fails_goes_back_to_the_agent_and_is_never_offered(self):
        task_id = self.run_task(
            finding(claim="x", evidence="file", path="settings.py", quote="TIMEOUT_SECONDS = 99999 invented line"),
            finding(claim="x", evidence="file", path="nothing.py", quote="TIMEOUT_SECONDS = 45 and more"),
            finding(claim="x", evidence="file", path="settings.py", quote="short"),
            finding(claim="x", evidence="command", command="echo hello", expected="goodbye"),
            finding(claim="x", evidence="document", reference=" "),
            finding(claim="x", evidence="guess"),
            base.call("record_finding", claim="x"))
        out = self.results(task_id)
        self.assertEqual(len(out), 7)
        self.assertTrue(all(o.startswith("error:") for o in out), out)
        self.assertIn("the quote is not in settings.py", out[0])
        self.assertIn("did not print the expected text", out[3])
        self.assertEqual(self.context.findings(str(self.repo)), [])

    def test_a_safe_command_is_rerun_and_a_risky_one_is_left_unverified(self):
        task_id = self.run_task(
            finding(claim="The greeting prints hello", evidence="command", command="echo hello world", expected="hello  world"),
            finding(claim="Cleanup removes build", evidence="command", command="rm -rf settings.py", expected="gone"),
            finding(claim="The runbook says restart nightly", evidence="document", reference="item 3, Runbook"),
            finding(claim="Tickets live in Linear", evidence="connector", reference="linear: issue ENG-1"))
        states = [(f["claim"], f["checked"]) for f in reversed(self.context.findings(str(self.repo)))]
        self.assertEqual(states, [("The greeting prints hello", True), ("Cleanup removes build", False),
                                  ("The runbook says restart nightly", False), ("Tickets live in Linear", False)])
        self.assertIn("unverified", self.results(task_id)[1])
        self.assertFalse([e for e in self.service.events(task_id) if e["type"] == "approval_requested"])  # never run, never asked

    def test_only_the_task_creator_or_the_host_owner_decides_and_edits_and_replaces(self):
        self.run_task(finding(claim="Old fact", evidence="command", command="echo one", expected="one"),
                      finding(claim="New fact", evidence="command", command="echo two", expected="two"),
                      finding(claim="Third", evidence="command", command="echo three", expected="three"))
        first, second, third = (f["id"] for f in reversed(self.context.findings(str(self.repo))))
        with self.assertRaises(PermissionError):
            self.service.decide_finding(first, BOB, "approve")
        with self.assertRaises(PermissionError):
            self.service.decide_finding(first, None, "approve")
        self.service.decide_finding(first, ALICE, "approve")
        with self.assertRaisesRegex(ValueError, "already approved"):
            self.service.decide_finding(first, ALICE, "approve")
        with self.assertRaisesRegex(ValueError, "only replace an approved"):
            self.service.decide_finding(second, ALICE, "approve", replaces=third)
        self.service.decide_finding(second, BOSS, "approve", claim="Newer fact, edited", replaces=first)
        self.service.decide_finding(third, ALICE, "reject")
        states = {f["id"]: (f["state"], f["claim"]) for f in self.context.findings(str(self.repo))}
        self.assertEqual(states, {first: ("replaced", "Old fact"), second: ("approved", "Newer fact, edited"),
                                  third: ("rejected", "Third")})

    def test_a_later_task_sees_approved_findings_only_word_for_word_and_marked_unverified(self):
        self.run_task(finding(claim="Payment calls time out after 45 seconds", evidence="file", path="settings.py",
                              quote="TIMEOUT_SECONDS = 45"),
                      finding(claim="The runbook says restart nightly", evidence="document", reference="Runbook p2"),
                      finding(claim="Not yet approved", evidence="command", command="echo x", expected="x"))
        ids = {f["claim"]: f["id"] for f in self.context.findings(str(self.repo))}
        self.service.decide_finding(ids["Payment calls time out after 45 seconds"], ALICE, "approve")
        self.service.decide_finding(ids["The runbook says restart nightly"], ALICE, "approve", claim="Restart nightly, per the runbook")
        self.provider.replies = iter([base.NO_TESTS, base.say("done")])
        later = self.service.submit(str(self.repo), "Another request", creator=BOB)
        [event] = [e for e in self.service.events(later) if e["type"] == "context"]
        self.assertEqual([(f["claim"], f["checked"]) for f in event["findings"]],
                         [("Restart nightly, per the runbook", False), ("Payment calls time out after 45 seconds", True)])
        system = self.provider.seen[-1][0]["text"]
        self.assertIn("- Payment calls time out after 45 seconds [checked by the Host; file settings.py]", system)
        self.assertIn("- Restart nightly, per the runbook [UNVERIFIED; document: Runbook p2]", system)
        self.assertNotIn("Not yet approved", system)

    def test_a_finding_is_hidden_while_the_file_it_rests_on_differs(self):
        self.run_task(finding(claim="Payment calls time out after 45 seconds", evidence="file", path="settings.py",
                              quote="TIMEOUT_SECONDS = 45"))
        self.service.decide_finding(self.context.findings(str(self.repo))[0]["id"], ALICE, "approve")
        self.commit(f"{LINE}\nRETRIES = 4\n")
        self.provider.replies = iter([base.NO_TESTS, base.say("done")])
        later = self.service.submit(str(self.repo), "Another request", creator=BOB)
        events = self.service.events(later)
        context = [e for e in events if e["type"] == "context"]
        self.assertTrue(not context or (context[0]["findings"] == [] and context[0]["findings_hidden"] == 1))

    def test_an_approved_finding_is_deleted_by_its_creator_or_the_host_owner_and_no_task_sees_it_again(self):
        self.run_task(finding(claim="Retries are 3", evidence="file", path="settings.py", quote="RETRIES = 3"),
                      finding(claim="Not decided", evidence="command", command="echo xyz", expected="xyz"))
        approved, offered = (f["id"] for f in reversed(self.context.findings(str(self.repo))))
        self.service.decide_finding(approved, ALICE, "approve")
        self.assertEqual([(f["state"], f["can_delete"]) for f in self.service.findings(str(self.repo), BOB)
                          if f["id"] == approved], [("approved", False)])
        with self.assertRaises(PermissionError):
            self.service.decide_finding(approved, BOB, "delete")
        with self.assertRaisesRegex(ValueError, "only an approved finding"):
            self.service.decide_finding(offered, ALICE, "delete")
        self.service.decide_finding(approved, BOSS, "delete")
        self.assertEqual([f["id"] for f in self.service.findings(str(self.repo), ALICE)], [offered])
        self.provider.replies = iter([base.NO_TESTS, base.say("done")])
        later = self.service.submit(str(self.repo), "Another request", creator=BOB)
        self.assertFalse([e for e in self.service.events(later) if e["type"] == "context"])

    def test_findings_of_another_repository_are_not_shown(self):
        self.start(base.say("done"))
        self.context.offer_finding("other/repo", "Secret of another repository", {"type": "document", "reference": "x"},
                                   False, "t0", ALICE)
        self.context.decide_finding(1, "approve", ALICE)
        task_id = self.service.submit(str(self.repo), "Look", creator=ALICE)
        self.assertFalse([e for e in self.service.events(task_id) if e["type"] == "context"])

    def test_a_question_task_may_offer_findings_too(self):
        self.start(finding(claim="Retries are 3", evidence="file", path="settings.py", quote="RETRIES = 3"), base.say("answer"))
        self.service.submit(str(self.repo), "How many retries?", creator=ALICE, ask=True)
        self.assertEqual(len(self.context.findings(str(self.repo))), 1)


class CompactionTest(unittest.TestCase):
    def test_approved_findings_are_in_the_instructions_word_for_word_before_and_after_a_summary(self):
        claim = "Payment calls time out after 45 seconds (the gateway drops slower ones)"
        events = [{"type": "submitted", "repo": "me/app", "request": "Look"},
                  {"type": "context", "passages": [], "items": 0, "unready": 0,
                   "findings": [{"id": 1, "claim": claim, "checked": True, "source": "file settings.py"}]},
                  {"type": "reply", "tool_calls": [], "text": "a"}, {"type": "reply", "tool_calls": [], "text": "b"}]
        for later in ([], [{"type": "summary", "upto": 2, "text": "Everything so far."},
                           {"type": "pruned", "upto": 3, "compact": True, "images_before": 0, "refs": {}}]):
            system = loop._messages(events + later)[0]
            self.assertIn(f"- {claim} [checked by the Host; file settings.py]", system["text"])


class FindingsWebTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    ask = test_web.WebTest.ask

    def test_routes_check_who_is_asking(self):
        store = Context(self.tmp / "events.db", HashEmbedder(), MemoryIndex(), owner=BOSS)
        service = TaskService(self.tmp / "events.db", Seeing([base.NO_TESTS, finding(
            claim="Tickets live in Linear", evidence="connector", reference="linear: ENG-1"), base.say("done")]),
            LocalSandbox, self.github, context=store)
        task_id = service.submit(str(self.repo), "Look", creator=ALICE)
        self.server = make_server(service, "127.0.0.1", 0, repo_ok=lambda repo, person=None: True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        repo = str(self.repo)
        listed = self.ask("GET", f"/api/findings?repo={repo}", user=BOB)[1]
        self.assertEqual([(f["claim"], f["state"], f["can_decide"]) for f in listed], [("Tickets live in Linear", "offered", False)])
        self.assertTrue(self.ask("GET", f"/api/findings?repo={repo}", user=ALICE)[1][0]["can_decide"])
        number = listed[0]["id"]
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/approve", {}, user=None)[0], 401)
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/approve", {}, BOB)[0], 403)
        self.assertEqual(self.ask("POST", "/api/findings/99/approve", {}, ALICE)[0], 404)
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/approve", {"claim": 5}, ALICE)[0], 400)
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/approve", {"claim": "Linear holds the tickets"}, ALICE)[0], 200)
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/reject", {}, ALICE)[0], 400)  # already decided
        self.assertEqual(self.ask("GET", f"/api/findings?repo={repo}", user=BOB)[1][0]["claim"], "Linear holds the tickets")
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/delete", {}, BOB)[0], 403)
        self.assertEqual(self.ask("POST", f"/api/findings/{number}/delete", {}, ALICE)[0], 200)
        self.assertEqual(self.ask("GET", f"/api/findings?repo={repo}", user=BOB)[1], [])


if __name__ == "__main__":
    unittest.main()
