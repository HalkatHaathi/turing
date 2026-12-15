"""Signing in: GitHub (faked at its HTTP edge), the dev login, sessions and what a forged or old cookie gets."""
import http.client
import json
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

from cloud_agent import auth
from cloud_agent.people import People
from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.service import TaskService
from cloud_agent.web import make_server

from . import test_task_service as base

EMAILS = [{"email": "Alice@Example.test", "verified": True}, {"email": "old@example.test", "verified": False}]


class FakeGitHub(HTTPServer):
    """Answers like github.com and api.github.com for one person; `login` is whatever it should call them."""

    def __init__(self):
        outer = self
        self.login, self.emails, self.seen = "Alice", EMAILS, []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, body, status=200):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self):
                form = urllib.parse.parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                outer.seen.append(form)
                self.reply({"access_token": "gho_secret"} if form["code"] == ["good"] else {"error": "bad_verification_code"})

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer gho_secret":
                    return self.reply({}, 401)
                self.reply({"login": outer.login} if self.path == "/user" else outer.emails)

        super().__init__(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}"


class AuthTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp

    def start(self, public_url="http://localhost:8080", dev_login=False, github=True, **options):
        self.fake = FakeGitHub()
        self.addCleanup(self.fake.server_close)
        self.addCleanup(self.fake.shutdown)
        self.sign_in = auth.GitHubSignIn("id", "secret", f"{public_url}/auth/callback", web=self.fake.url, api=self.fake.url) \
            if github else None
        service = TaskService(self.tmp / "events.db", ScriptedProvider([]), LocalSandbox, self.github)
        options.setdefault("people", People(bootstrap=["alice@example.test"]))
        self.server = make_server(service, "127.0.0.1", 0, public_url=public_url, github=self.sign_in,
                                  dev_login=dev_login, **options)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, method, path, body=None, cookie=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        if cookie:
            headers["Cookie"] = f"session={cookie}"
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        data = response.read().decode()
        connection.close()
        return response.status, data, response

    def sign_in_as_alice(self):
        _, _, redirect = self.ask("GET", "/auth/login")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(redirect.getheader("Location")).query)["state"][0]
        status, _, response = self.ask("GET", f"/auth/callback?code=good&state={state}")
        self.assertEqual((status, response.getheader("Location")), (302, "/"))
        return response.getheader("Set-Cookie")

    def token(self, set_cookie):
        return set_cookie.split(";")[0].removeprefix("session=")

    def test_the_sign_in_page_offers_github_and_login_goes_to_github_with_a_state(self):
        self.start()
        self.assertIn("Sign in with GitHub", self.ask("GET", "/auth/signin")[1])
        status, _, response = self.ask("GET", "/auth/login")
        where = urllib.parse.urlsplit(response.getheader("Location"))
        query = urllib.parse.parse_qs(where.query)
        self.assertEqual((status, where.path), (302, "/login/oauth/authorize"))
        self.assertEqual((query["client_id"], query["scope"], query["redirect_uri"]),
                         (["id"], ["repo user:email"], ["http://localhost:8080/auth/callback"]))
        self.assertGreater(len(query["state"][0]), 20)

    def test_signing_in_sets_a_session_cookie_that_names_the_person(self):
        self.start()
        cookie = self.sign_in_as_alice()
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)  # plain http on a laptop
        self.assertEqual(json.loads(self.ask("GET", "/api/me", cookie=self.token(cookie))[1]), {"person": "alice", "admin": False})
        self.assertNotIn("gho_secret", cookie)

    def test_the_secure_flag_is_set_when_the_public_address_is_https(self):
        self.start(public_url="https://turing.example")
        self.assertIn("Secure", self.sign_in_as_alice())

    def test_only_verified_emails_are_kept(self):
        self.start()
        self.assertEqual(self.sign_in.finish(self.state(), "good")["emails"], ["alice@example.test"])

    def state(self):
        return urllib.parse.parse_qs(urllib.parse.urlsplit(self.sign_in.start()).query)["state"][0]

    def test_a_wrong_missing_or_reused_state_is_refused(self):
        self.start()
        for query in ("code=good&state=nope", "code=good", "state=x"):
            self.assertEqual(self.ask("GET", f"/auth/callback?{query}")[0], 400, query)
        state = self.state()
        self.assertEqual(self.ask("GET", f"/auth/callback?code=good&state={state}")[0], 302)
        self.assertEqual(self.ask("GET", f"/auth/callback?code=good&state={state}")[0], 400)

    def test_a_state_that_took_too_long_is_refused(self):
        now = [1000.0]
        self.start()
        self.sign_in.clock = lambda: now[0]
        state = self.state()
        now[0] += auth.STATE_SECONDS + 1
        with self.assertRaises(auth.SignInError):
            self.sign_in.finish(state, "good")

    def test_a_code_github_refuses_or_an_error_signs_nobody_in(self):
        self.start()
        self.assertEqual(self.ask("GET", f"/auth/callback?code=bad&state={self.state()}")[0], 400)
        self.assertEqual(self.ask("GET", "/auth/callback?error=access_denied")[0], 400)

    def test_a_login_that_is_not_a_github_name_is_refused(self):
        self.start()
        self.fake.login = "../root;x"
        self.assertEqual(self.ask("GET", f"/auth/callback?code=good&state={self.state()}")[0], 400)

    def test_a_forged_or_unknown_cookie_gets_nothing(self):
        self.start()
        for cookie in ("forged", "x" * 43, ""):
            self.assertEqual(self.ask("GET", "/api/me", cookie=cookie)[0], 401)
        self.assertEqual(self.ask("GET", "/api/me")[0], 401)

    def test_a_session_ends_after_thirty_days(self):
        now = [1000.0]
        self.start(sessions=auth.Sessions(clock=lambda: now[0]))
        token = self.token(self.sign_in_as_alice())
        self.assertEqual(self.ask("GET", "/api/me", cookie=token)[0], 200)
        now[0] += auth.SESSION_SECONDS + 1
        self.assertEqual(self.ask("GET", "/api/me", cookie=token)[0], 401)

    def test_signing_out_ends_the_session_and_the_old_cookie_cannot_be_replayed(self):
        self.start()
        token = self.token(self.sign_in_as_alice())
        status, _, response = self.ask("POST", "/auth/logout", cookie=token)
        self.assertEqual((status, response.getheader("Location")), (303, "/auth/signin"))
        self.assertIn("Max-Age=0", response.getheader("Set-Cookie"))
        self.assertEqual(self.ask("GET", "/api/me", cookie=token)[0], 401)

    def test_a_page_of_another_site_cannot_sign_a_person_out_or_act_for_them(self):
        self.start()
        token = self.token(self.sign_in_as_alice())
        status, _, _ = self.ask("POST", "/auth/logout", cookie=token, Origin="https://evil.example")
        self.assertEqual(status, 403)
        self.assertEqual(self.ask("GET", "/api/me", cookie=token)[0], 200)

    def test_the_tailscale_header_no_longer_means_anything(self):
        self.start()
        self.assertEqual(self.ask("GET", "/api/me", **{"Tailscale-User-Login": "alice@example.test"})[0], 401)

    def test_a_stranger_cannot_enter_but_a_person_invited_can(self):
        self.start(people=People(bootstrap=["barnamoy@example.test"]))
        _, page, response = self.ask("GET", f"/auth/callback?code=good&state={self.state()}")
        self.assertEqual(_, 403)
        self.assertIn("not been invited", page)
        self.assertIsNone(response.getheader("Set-Cookie"))
        self.server.people.admit("barnamoy", ["barnamoy@example.test"])
        self.server.people.invite("barnamoy", "alice@example.test")
        self.assertIsNotNone(self.sign_in_as_alice())

    def test_dev_login_applies_the_same_rule(self):
        self.start(github=False, dev_login=True, people=People(bootstrap=["barnamoy@example.test"]))
        form = {"Content-Type": "application/x-www-form-urlencoded"}
        self.assertEqual(self.ask("POST", "/auth/dev", "as=jim", **form)[0], 403)
        self.assertEqual(self.ask("POST", "/auth/dev", "as=barnamoy", **form)[0], 303)

    def test_without_github_or_dev_login_the_page_says_sign_in_is_not_set_up(self):
        self.start(github=False)
        status, page, _ = self.ask("GET", "/auth/signin")
        self.assertEqual(status, 503)
        self.assertIn("GITHUB_CLIENT_ID", page)
        self.assertEqual(self.ask("GET", "/auth/login")[0], 401)

    def test_dev_login_signs_in_as_a_made_up_person(self):
        self.start(github=False, dev_login=True)
        self.assertIn("alice", self.ask("GET", "/auth/signin")[1])
        status, _, response = self.ask("POST", "/auth/dev", "as=alice", **{"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(status, 303)
        token = self.token(response.getheader("Set-Cookie"))
        self.assertEqual(json.loads(self.ask("GET", "/api/me", cookie=token)[1]), {"person": "alice", "admin": False})
        self.assertEqual(self.ask("POST", "/auth/dev", "as=mallory")[0], 400)

    def test_dev_login_is_off_unless_asked_for(self):
        self.start()
        self.assertEqual(self.ask("POST", "/auth/dev", "as=alice")[0], 401)

    def test_dev_login_refuses_to_serve_off_this_machine(self):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([]), LocalSandbox, self.github)
        with self.assertRaises(ValueError):
            make_server(service, "0.0.0.0", 0, dev_login=True)

    def test_sessions_survive_a_restart_and_a_copy_of_the_file_holds_no_token(self):
        path = self.tmp / "sessions.db"
        token = auth.Sessions(path).start("alice")
        self.assertEqual(auth.Sessions(path).person(token), "alice")
        self.assertNotIn(token.encode(), path.read_bytes())
        self.assertEqual(path.stat().st_mode & 0o077, 0)


    def test_the_github_token_is_kept_encrypted_replaced_at_each_sign_in_and_kept_from_strangers(self):
        tokens = auth.Tokens(self.tmp / "events.db")
        self.start(tokens=tokens)
        self.sign_in_as_alice()
        self.assertEqual(tokens.get("alice"), "gho_secret")
        self.assertNotIn(b"gho_secret", (self.tmp / "events.db.tokens").read_bytes())
        self.assertEqual(oct((self.tmp / "events.db.tokens").stat().st_mode & 0o777), "0o600")
        self.fake.seen.clear()
        tokens.set("alice", "older")  # a revoked one, replaced by signing in again
        self.sign_in_as_alice()
        self.assertEqual(tokens.get("alice"), "gho_secret")
        self.assertIsNone(tokens.get("jim"))
        self.fake.login = "jim"  # not invited: refused, and no token kept for them
        self.start(tokens=tokens, people=People(bootstrap=["nobody@example.test"]))
        _, _, redirect = self.ask("GET", "/auth/login")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(redirect.getheader("Location")).query)["state"][0]
        self.assertEqual(self.ask("GET", f"/auth/callback?code=good&state={state}")[0], 403)
        self.assertIsNone(tokens.get("jim"))

if __name__ == "__main__":
    unittest.main()
