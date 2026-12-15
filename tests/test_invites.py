"""Invites: who may enter the first time, and who may watch whose Tasks (one way, never passed on)."""
import unittest

from cloud_agent.people import People

from . import test_task_service as base
from . import test_web

ALICE, BOB, CAROL, DAN = (f"{n}@example.test" for n in ("alice", "bob", "carol", "dan"))


class PeopleTest(unittest.TestCase):
    def test_a_stranger_is_refused_and_an_invited_or_bootstrap_email_is_let_in(self):
        people = People(bootstrap=[ALICE])
        self.assertFalse(people.admit("mallory", ["mallory@example.test"]))
        self.assertFalse(people.admit("nobody", []))
        self.assertTrue(people.admit("alice", [ALICE.upper()]))
        people.invite("alice", BOB)
        self.assertTrue(people.admit("bob", ["other@example.test", BOB]))

    def test_an_invite_waits_for_someone_who_has_not_signed_in_yet(self):
        people = People(bootstrap=[ALICE])
        people.admit("alice", [ALICE])
        people.invite("alice", CAROL.upper())
        self.assertEqual(people.invited("alice"), [{"email": CAROL, "signed_in": False}])
        self.assertTrue(people.admit("carol", [CAROL]))
        self.assertEqual(people.invited("alice"), [{"email": CAROL, "signed_in": True}])
        self.assertEqual(people.invited_me("carol"), ["alice"])

    def test_once_in_a_person_stays_a_teammate_when_every_invite_is_removed(self):
        people = People(bootstrap=[ALICE])
        people.admit("alice", [ALICE])
        people.invite("alice", BOB)
        people.admit("bob", [BOB])
        people.uninvite("alice", BOB)
        self.assertTrue(people.admit("bob", [BOB]))
        self.assertFalse(people.can_watch("bob", "alice"))

    def test_an_invite_is_one_way_and_not_passed_on(self):
        people = People(bootstrap=[ALICE, DAN])
        for login, email in (("alice", ALICE), ("dan", DAN)):
            people.admit(login, [email])
        people.invite("alice", BOB)
        people.admit("bob", [BOB])
        self.assertTrue(people.can_watch("bob", "alice"))
        self.assertFalse(people.can_watch("alice", "bob"))  # alice must invite back
        people.invite("bob", DAN)  # bob shows dan his own, not alice's
        self.assertTrue(people.can_watch("dan", "bob"))
        self.assertFalse(people.can_watch("dan", "alice"))

    def test_bad_self_and_repeated_invites(self):
        people = People(bootstrap=[ALICE])
        people.admit("alice", [ALICE])
        for bad in ("", "nobody", "a@b", "x" * 300 + "@example.test", None):
            with self.assertRaises(ValueError):
                people.invite("alice", bad)
        with self.assertRaises(ValueError):
            people.invite("alice", ALICE)
        people.invite("alice", BOB)
        people.invite("alice", BOB)
        self.assertEqual(len(people.invited("alice")), 1)


class VisibilityTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    start, ask, introduce, submit, until = (getattr(test_web.WebTest, n) for n in ("start", "ask", "introduce", "submit", "until"))

    def test_a_person_nobody_invited_sees_no_trace_of_a_task(self):
        self.start(test_web.WRITE, base.say("done"))
        task_id = self.submit(ALICE)
        self.until(task_id, "pull_request_opened")
        self.assertEqual(self.ask("GET", "/api/tasks", user=CAROL)[1], [])
        for method, path in (("GET", f"/api/tasks/{task_id}"), ("GET", f"/api/tasks/{task_id}/events"),
                             ("GET", f"/api/tasks/{task_id}/changes"), ("POST", f"/api/tasks/{task_id}/stop"),
                             ("GET", f"/editor/{task_id}/"), ("GET", f"/api/tasks/{task_id}/files")):
            self.assertEqual(self.ask(method, path, {} if method == "POST" else None, user=CAROL)[0], 404, path)

    def test_an_invited_person_watches_everything_but_controls_nothing(self):
        self.start(test_web.WRITE, base.say("done"))
        task_id = self.submit(ALICE)
        self.until(task_id, "pull_request_opened")
        status, task, _ = self.ask("GET", f"/api/tasks/{task_id}", user=BOB)
        self.assertEqual((status, task["mine"], task["editor"], task["watch"]), (200, False, False, False))
        self.assertEqual([t["id"] for t in self.ask("GET", "/api/tasks", user=BOB)[1]], [task_id])
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}/events", user=BOB)[0], 200)
        for step in ("stop", "message", "approve", "mode", "resume", "sandbox", "delete"):
            self.assertEqual(self.ask("POST", f"/api/tasks/{task_id}/{step}", {"text": "x"}, user=BOB)[0], 403, step)
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}/files", user=BOB)[0], 403)
        self.assertEqual(self.ask("GET", f"/editor/{task_id}/", user=BOB)[0], 403)

    def test_removing_an_invite_hides_the_tasks_again_at_once(self):
        self.start(test_web.WRITE, base.say("done"))
        task_id = self.submit(ALICE)
        self.until(task_id, "pull_request_opened")
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}", user=BOB)[0], 200)
        self.assertEqual(self.ask("POST", "/api/invites/remove", {"email": BOB}, user=ALICE)[0], 201)
        self.assertEqual(self.ask("GET", f"/api/tasks/{task_id}", user=BOB)[0], 404)
        self.assertEqual(self.ask("GET", "/api/tasks", user=BOB)[1], [])
        self.assertEqual(self.ask("GET", "/api/tasks", user=ALICE)[1][0]["id"], task_id)  # alice's own are untouched

    def test_one_way_and_not_passed_on_over_the_api(self):
        self.start(base.say("one"), base.say("two"))
        mine = self.submit(ALICE)
        self.introduce(CAROL, DAN)
        self.server.people.uninvite(ALICE, BOB)  # only carol is invited, by alice
        self.server.people.invite(ALICE, CAROL)
        theirs = self.submit(CAROL)
        self.assertEqual(self.ask("GET", f"/api/tasks/{mine}", user=CAROL)[0], 200)
        self.assertEqual(self.ask("GET", f"/api/tasks/{theirs}", user=ALICE)[0], 404)  # carol has not invited alice
        self.assertEqual(self.ask("GET", f"/api/tasks/{mine}", user=DAN)[0], 404)  # carol's invite to dan is hers alone
        self.assertEqual(self.ask("GET", f"/api/tasks/{theirs}", user=DAN)[0], 200)

    def test_the_invites_api_lists_adds_and_removes(self):
        self.start()
        self.assertEqual(self.ask("POST", "/api/invites", {"email": "Dana@Example.test"}, user=ALICE)[1]["invited"][-1],
                         {"email": "dana@example.test", "signed_in": False})
        for bad in ({"email": "nope"}, {"email": ALICE}, {}):
            self.assertEqual(self.ask("POST", "/api/invites", bad, user=ALICE)[0], 400, bad)
        self.assertEqual(self.ask("GET", "/api/invites", user=BOB)[1]["invited_me"], ["alice@example.test"])
        self.assertEqual(self.ask("GET", "/api/invites", user=None)[0], 401)
        self.assertEqual(self.ask("POST", "/api/invites/remove", {"email": "dana@example.test"}, user=ALICE)[0], 201)
        self.assertNotIn("dana@example.test", [i["email"] for i in self.ask("GET", "/api/invites", user=ALICE)[1]["invited"]])


if __name__ == "__main__":
    unittest.main()
