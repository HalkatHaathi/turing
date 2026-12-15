"""Sign-in sessions and sign-in failures, counted without saying who they were."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cloud_agent import auth, insights
from cloud_agent.insights import Insights
from cloud_agent.people import People

from . import test_auth


class Clock:
    now = 1_700_000_000.0

    def __call__(self):
        return self.now


class Counted:
    def setUp(self):
        self.clock = Clock()
        self.store = Insights(clock=self.clock)
        insights.use(self.store)
        self.addCleanup(insights.use, None)

    def rows(self, operation):
        return [r for r in self.store.read(0, integration="signin") if r["operation"] == operation]

    def failures(self):
        return {r["kind"]: r["calls"] for r in self.rows("failure")}


class SessionsTest(Counted, unittest.TestCase):
    def test_a_session_is_counted_when_it_starts_and_how_long_it_lasted_when_it_ends(self):
        sessions = auth.Sessions(clock=self.clock)
        token = sessions.start("ada")
        self.clock.now += 90
        sessions.end(token)
        sessions.end(token)  # a second sign-out counts nothing
        by = {r["outcome"]: r for r in self.rows("session")}
        self.assertEqual((by["started"]["calls"], by["ended"]["calls"], by["ended"]["seconds"]), (1, 1, 90))
        self.assertEqual({r["who"] for r in self.rows("session")}, {self.store.person_id("ada")})

    def test_a_session_that_ran_out_is_counted_when_it_is_cleared(self):
        sessions = auth.Sessions(clock=self.clock)
        sessions.start("ada")
        self.clock.now += auth.SESSION_SECONDS + 5
        sessions.start("bob")
        by = {}
        for r in self.rows("session"):
            by[r["outcome"]] = by.get(r["outcome"], 0) + r["calls"]
        self.assertEqual(by, {"started": 2, "expired": 1})

    def test_a_person_is_active_once_an_hour_however_often_they_ask(self):
        sessions = auth.Sessions(clock=self.clock)
        token = sessions.start("ada")
        for _ in range(5):
            sessions.person(token)
        sessions.person("forged")
        self.assertEqual(sum(r["calls"] for r in self.rows("active")), 1)
        self.clock.now += 3600
        sessions.person(token)
        self.assertEqual(sum(r["calls"] for r in self.rows("active")), 2)

    def test_sessions_from_before_have_no_start_and_still_work(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "s.db"
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE sessions (hash TEXT PRIMARY KEY, person TEXT NOT NULL, expires REAL NOT NULL)")
            token = "old-token"
            db.execute("INSERT INTO sessions VALUES (?, 'ada', ?)", (auth.Sessions._hash(token), self.clock.now + 100))
            db.commit()
            db.close()
            sessions = auth.Sessions(path, clock=self.clock)
            self.assertEqual(sessions.person(token), "ada")
            sessions.end(token)
            self.assertEqual(self.rows("session"), [])


class FailuresTest(Counted, unittest.TestCase):
    # the same server and GitHub stand-in as the sign-in tests, without their tests
    start, ask, state = test_auth.AuthTest.start, test_auth.AuthTest.ask, test_auth.AuthTest.state
    sign_in_as_alice = test_auth.AuthTest.sign_in_as_alice

    def setUp(self):
        test_auth.AuthTest.setUp(self)
        Counted.setUp(self)

    def test_each_way_a_sign_in_fails_has_its_own_kind(self):
        self.start(people=People(bootstrap=["barnamoy@example.test"]))
        self.ask("GET", "/auth/callback?code=good&state=nope")                       # not a sign-in this page started
        self.ask("GET", f"/auth/callback?code=bad&state={self.state()}")             # GitHub refuses the code
        self.ask("GET", "/auth/callback?error=access_denied")                        # the person said no
        self.fake.login = "../root;x"
        self.ask("GET", f"/auth/callback?code=good&state={self.state()}")            # not a name GitHub allows
        self.fake.login = "alice"
        self.ask("GET", f"/auth/callback?code=good&state={self.state()}")            # not invited
        self.assertEqual(self.failures(), {"bad_state": 1, "code_refused": 1, "github_error": 1, "bad_login": 1, "not_invited": 1})
        self.assertEqual({r["who"] for r in self.rows("failure")}, {""})  # who could not sign in is not kept

    def test_a_successful_sign_in_starts_a_session_and_nothing_else_is_counted_as_failing(self):
        self.start()
        self.sign_in_as_alice()
        self.assertEqual((self.failures(), sum(r["calls"] for r in self.rows("session"))), ({}, 1))

    def test_dev_login_of_nobody_in_the_list_is_a_failure(self):
        self.start(github=False, dev_login=True)
        self.ask("POST", "/auth/dev", "as=mallory", **{"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(self.failures(), {"unknown_person": 1})

    def test_the_logins_never_reach_the_store(self):
        self.start()
        self.sign_in_as_alice()
        self.assertNotIn("alice", repr(self.store.read(0)))

