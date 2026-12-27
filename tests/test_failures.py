"""The Failure log: messages are cleaned locally, checked by a model, and kept only if both held."""
import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from cloud_agent import failures, insights
from cloud_agent.failures import FailureLog, model_check, scrub
from cloud_agent.insights import Insights

from . import test_task_service as base
from . import test_web


class ScrubTest(unittest.TestCase):
    def test_what_could_identify_a_person_or_open_a_door_is_taken_out(self):
        for text, hidden in (
                ("GET https://api.github.com/repos/acme/payroll/pulls?access_token=abc failed", ("payroll", "abc", "acme")),
                ("401 for ada@example.test", ("ada", "example")),
                ("Authorization: Bearer ghp_abcdefghijklmnopqrstuvwx1234", ("ghp_",)),
                ("cannot read /Users/ada/work/notes.py", ("ada", "notes")),
                ("connect to 10.0.0.12:6333 failed", ("10.0.0.12",)),
                ("clone acme/payroll failed", ("acme", "payroll")),
                ("key sk-ant-abc12345678 refused", ("sk-ant",)),
                ("hash 3f2a9b8c7d6e5f4a3b2c1d0e9f8a7b6c", ("3f2a9b8c",)),
                ("api_key=hunter2hunter2", ("hunter2",)),
                ('{"api_key": "hunter2"}', ("hunter2",)),
                ("Incorrect API key provided: sk-proj-****wxyz.", ("sk-", "wxyz")),
                ("Incorrect API key provided: sk-ab...wxyz.", ("sk-", "wxyz")),
                ("xoxb-1111111111-2222222222-fakefakefakefake", ("xoxb", "fakefake"))):
            self.assertFalse([h for h in hidden if h in scrub(text)], (text, scrub(text)))

    def test_what_says_why_stays_and_a_long_message_is_cut(self):
        self.assertEqual(scrub("Provider answered 529 overloaded; Content-Type application/json"),
                         "Provider answered 529 overloaded; Content-Type application/json")
        self.assertEqual(scrub("connect to http://qdrant.internal:6333/collections failed"), "connect to http://qdrant.internal failed")
        self.assertEqual(len(scrub("x" * 5000)), failures.LONG)


class Model:
    def __init__(self, answer):
        self.answer, self.seen = answer, []

    def complete(self, messages, tools):
        self.seen.append(messages[0]["text"])
        if isinstance(self.answer, Exception):
            raise self.answer
        return {"text": self.answer}


class CheckTest(unittest.TestCase):
    def test_the_models_answer_is_filtered_again(self):
        self.assertEqual(model_check(Model("could not reach ada@example.test"), "x"), "could not reach <email>")

    def test_an_answer_that_cannot_be_trusted_is_dropped(self):
        for answer in ("NONE", "none.", "", "y" * 2000, RuntimeError("away")):
            self.assertIsNone(model_check(Model(answer), "x"), answer)


class JevTest(unittest.TestCase):
    """The Jev check, against a local stand-in for OpenRouter's /decisions."""

    def serve(self, answer):
        seen = self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.path, self.headers["Authorization"], json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                code, body = answer
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)
        return f"http://127.0.0.1:{server.server_port}/api/v1"

    def check(self, answer, store=None):
        return failures.jev_check("sk-test", self.serve(answer))

    def test_a_low_chance_keeps_the_filtered_text_and_a_high_one_keeps_nothing(self):
        for chance, kept in ((0.06, "Bad credentials for <email>"), (0.49, "Bad credentials for <email>"), (0.5, None), (0.99, None)):
            check = self.check((200, {"answers": {"sensitive": {"type": "noul", "noul": chance}}}))
            self.assertEqual(check("ada", "Bad credentials for <email>"), kept, chance)

    def test_it_asks_one_typed_question_with_only_the_filtered_text_and_the_key_in_the_header(self):
        check = self.check((200, {"answers": {"sensitive": {"noul": 0.0}}}))
        check("ada", "refused")
        [(path, auth, body)] = self.seen
        self.assertEqual((path, auth, body["model"], body["state"]), ("/api/v1/decisions", "Bearer sk-test", failures.JEV_MODEL, ["refused"]))
        self.assertEqual(list(body["questions"]), ["sensitive"])
        self.assertNotIn("ada", json.dumps(body))  # not the person either

    def test_anything_odd_fails_closed(self):
        for answer in ((500, {}), (200, {}), (200, {"answers": {}}), (200, {"answers": {"sensitive": {"noul": "high"}}}),
                       (401, {"error": "bad key"})):
            self.assertIsNone(self.check(answer)("ada", "refused"), answer)
        self.assertIsNone(failures.jev_check("k", "http://127.0.0.1:1/api/v1")("ada", "refused"))  # nothing listening


class LogTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.store, self.asked = Path(tmp.name), Insights(), []
        self.answer = lambda login, text: self.asked.append((login, text)) or "service refused the key"

    def log(self, **kwargs):
        return FailureLog(self.dir / "db", self.store, lambda *a: self.answer(*a), sync=True, **kwargs)

    def test_a_failure_is_checked_once_per_group_and_counted(self):
        log = self.log()
        for n in (1, 2, 3):
            log.record("github", "api_get", "http_401", f"Bad credentials for ada@example.test (request {n})", "ada", "c058d6024f3d")
        self.assertEqual(self.asked, [("ada", "Bad credentials for <email> (request 1)")])  # the model never sees the raw text
        [group] = log.groups("ada")
        self.assertEqual((group["message"], group["state"], group["count"], group["task_id"]),
                         ("service refused the key", "checked", 3, "c058d6024f3d"))

    def test_nothing_unchecked_is_kept(self):
        for answer in (lambda *a: None, lambda *a: (_ for _ in ()).throw(RuntimeError("away"))):
            self.answer = answer
            log = self.log()
            log.record("github", "api_get", "http_401", "secret reason", "ada")
            [group] = log.groups("ada")
            self.assertEqual((group["message"], group["state"]), ("", "kind_only"))
            self.assertNotIn(b"secret reason", Path(f"{self.dir}/db.failures").read_bytes())
            Path(f"{self.dir}/db.failures").unlink()

    def test_without_a_check_only_the_kind_is_kept(self):
        log = FailureLog(self.dir / "db", self.store, None, sync=True)
        log.record("qdrant", "post", "oserror", "refused", None)
        self.assertEqual(log.groups()[0]["state"], "kind_only")

    def test_an_owner_sees_their_own_and_the_admin_all_without_the_task(self):
        log = self.log()
        log.record("github", "api_get", "http_401", "a", "ada", "aaaaaaaaaaaa")
        log.record("github", "api_get", "http_500", "b", "bob", "bbbbbbbbbbbb")
        log.record("qdrant", "post", "oserror", "c", None)
        self.assertEqual([g["kind"] for g in log.groups("ada")], ["http_401"])
        self.assertEqual({g["kind"] for g in log.groups()}, {"http_401", "http_500", "oserror"})
        self.assertTrue(all("task_id" not in g for g in log.groups()))
        raw = Path(f"{self.dir}/db.failures").read_bytes()
        for name in (b"ada", b"bob"):
            self.assertNotIn(name, raw)  # people are kept as opaque ids

    def test_checks_are_capped_per_hour(self):
        log = self.log()
        for n in range(failures.CHECKS_PER_HOUR + 5):
            log.record("github", "api_get", "http_401", f"reason {'x' * n}", "ada")
        self.assertEqual(len(self.asked), failures.CHECKS_PER_HOUR)
        self.assertEqual(sum(g["state"] == "kind_only" for g in log.groups("ada")), 5)

    def test_old_groups_are_dropped(self):
        now = [1_700_000_000.0]
        log = self.log(clock=lambda: now[0])
        log.record("github", "api_get", "http_401", "a", "ada")
        now[0] += (failures.KEEP_DAYS + 1) * 86400
        log.prune()
        self.assertEqual(log.groups(), [])


class HookTest(LogTest):
    def test_a_failed_timed_call_is_logged_for_the_person_and_task_it_was_for_and_the_check_does_not_log_itself(self):
        log = self.log()
        insights.use(self.store)
        insights.failed = log.record
        self.addCleanup(insights.use, None)
        self.addCleanup(setattr, insights, "failed", None)
        with insights.working_for("ada", "c058d6024f3d"):
            with self.assertRaises(OSError):
                with insights.timed("qdrant", "post"):
                    raise OSError("refused by 10.0.0.1")
        [group] = log.groups("ada")
        self.assertEqual((group["integration"], group["kind"], group["task_id"]), ("qdrant", "oserror", "c058d6024f3d"))
        self.answer = lambda login, text: self._failing()
        log.record("provider", "complete", "http_500", "boom", "ada")
        self.assertEqual(len(log.groups("ada")), 2)  # the check's own failure added nothing

    def _failing(self):
        with insights.working_for(insights.CHECKING, None):
            with self.assertRaises(OSError):
                with insights.timed("provider", "complete"):
                    raise OSError("down")
        return None


class WebFailuresTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    start, ask, introduce = (getattr(test_web.WebTest, n) for n in ("start", "ask", "introduce"))
    ADA, BOB = "alice@example.test", "bob@example.test"

    def test_an_owner_sees_their_own_failures_and_the_admin_all_without_the_task(self):
        store = Insights()
        insights.use(store)
        self.addCleanup(insights.use, None)
        service = self.start()
        service.failures = FailureLog(self.tmp / "events.db", store, lambda login, text: "refused", sync=True)
        self.server.people.admins.add(self.BOB)
        service.failures.record("github", "api_get", "http_401", "x", self.ADA, "c058d6024f3d")
        [mine] = self.ask("GET", "/api/failures", user=self.ADA)[1]
        self.assertEqual((mine["message"], mine["task_id"]), ("refused", "c058d6024f3d"))
        self.assertEqual(self.ask("GET", "/api/failures", user=self.BOB)[1], [])
        [theirs] = self.ask("GET", "/api/insights/failures", user=self.BOB)[1]
        self.assertNotIn("task_id", theirs)
        self.assertEqual(self.ask("GET", "/api/insights/failures", user=self.ADA)[0], 404)
        self.assertEqual(self.ask("GET", "/api/insights/failures", user=None)[0], 401)


if __name__ == "__main__":
    unittest.main()
