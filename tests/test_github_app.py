"""The real GitHub adapter, driven through the Task service against stand-ins on this machine."""
import base64
import json
import subprocess
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from cloud_agent.fakes import LocalSandbox, ScriptedProvider
from cloud_agent.github import GitHubApp
from cloud_agent.service import TaskService

from .test_task_service import NO_TESTS, call, say

TOKEN = "ghs_stand_in_token"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout


def unpad(part):
    return base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))


class GitHubAppTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(TaskService.close_live)
        self.tmp = Path(tmp.name)
        self.remote = self.tmp / "remotes" / "me" / "project.git"
        seed = self.tmp / "seed"
        seed.mkdir()
        git(seed, "init", "-q", "-b", "trunk")
        (seed / "greeting.txt").write_text("hello\n")
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "init")
        git(self.tmp, "clone", "-q", "--bare", str(seed), str(self.remote))
        self.seed = seed
        self.key = self.tmp / "app.pem"
        subprocess.run(["openssl", "genrsa", "-out", str(self.key), "2048"], check=True, capture_output=True)
        self.requests = []
        self.refuse_drafts = False
        self.failures, self.existing = 0, []
        self.pulls, self.more = None, {}  # what to answer for pull requests of any state, and for other paths
        test = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                test.requests.append((self.command, self.path, self.headers["Authorization"], body))
                routes = {
                    "/repos/me/project/installation": (200, {"id": 42}),
                    "/app/installations/42/access_tokens": (201, {"token": TOKEN}),
                    "/repos/me/project": (200, {"default_branch": "trunk"}),
                    "/repos/me/project/pulls": (201, {"html_url": "https://github.test/me/project/pull/1"}),
                }
                routes["/repos/me/project/branches/trunk"] = (200, {"commit": {"sha": test.trunk()}})
                status, answer = routes.get(self.path, (404, {"message": "Not Found"}))
                if self.path in test.more:
                    status, answer = 200, test.more[self.path]
                if self.path.startswith("/repos/me/project/pulls?"):
                    status, answer = 200, test.pulls if test.pulls is not None and "state=all" in self.path else test.existing
                if self.command == "POST" and self.path.endswith("/pulls") and test.failures:
                    test.failures -= 1
                    status, answer = 502, {"message": "Bad Gateway"}
                if self.command == "POST" and self.path.endswith("/pulls") and test.existing:
                    status, answer = 422, {"message": "A pull request already exists"}
                if self.path.endswith("/pulls") and body and body["draft"] and test.refuse_drafts:
                    status, answer = 422, {"message": "Draft pull requests are not supported"}
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

            do_GET = do_POST = handle_any

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.github = GitHubApp("1234", self.key, api_url=f"http://127.0.0.1:{server.server_port}",
                                git_url=f"file://{self.tmp}/remotes")

    def trunk(self):
        return git(self.remote, "rev-parse", "trunk").strip()

    def test_the_head_and_the_state_of_a_pull_request_are_read_from_github(self):
        self.assertEqual(self.github.head("me/project"), self.trunk())
        self.pulls = []
        self.assertEqual(self.github.pull_request_info("me/project", "agent/x")["state"], None)
        pr = {"html_url": "https://github.test/me/project/pull/7", "number": 7}
        for given, state in (({"state": "open"}, "open"), ({"state": "closed", "merged_at": "2026-01-01"}, "merged"),
                             ({"state": "closed", "merged_at": None}, "closed")):
            self.pulls = [{**pr, **given}]
            self.assertEqual(self.github.pull_request_info("me/project", "agent/x")["state"], state)

    def test_comments_of_all_three_kinds_are_read_with_who_wrote_them(self):
        self.pulls = [{"html_url": "https://github.test/me/project/pull/7", "number": 7, "state": "closed"}]
        person = {"login": "ann", "type": "User"}
        self.more = {
            "/repos/me/project/issues/7/comments": [{"body": "talk", "user": person, "author_association": "MEMBER"}],
            "/repos/me/project/pulls/7/comments": [{"body": "line", "user": {"login": "ci[bot]", "type": "Bot"},
                                                      "author_association": "NONE"}],
            "/repos/me/project/pulls/7/commits": [{"sha": "abc"}],
            "/repos/me/project/commits/abc/comments": [{"body": "on the commit", "user": person,
                                                        "author_association": "OWNER"}],
        }
        info = self.github.pull_request_info("me/project", "agent/x")
        self.assertEqual([(c["kind"], c["author"], c["bot"]) for c in info["comments"]],
                         [("conversation", "ann", False), ("review", "ci[bot]", True), ("commit", "ann", False)])
        self.assertFalse(info["private"])

    def run_task(self, *replies, repo="me/project"):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([NO_TESTS, *replies]),
                              LocalSandbox, self.github)
        task_id = service.submit(repo, "Greet the world")
        return service, task_id, service.task(task_id)

    CHANGE = call("write_file", path="greeting.txt", content="hello world\n")

    def test_a_task_pushes_a_branch_and_opens_a_pull_request(self):
        _, task_id, task = self.run_task(self.CHANGE, say("Greeted the world."))
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual(task["pull_request"], "https://github.test/me/project/pull/1")
        branch = f"agent/{task_id}"
        self.assertEqual(git(self.remote, "show", f"{branch}:greeting.txt"), "hello world\n")
        self.assertEqual(git(self.remote, "show", "trunk:greeting.txt"), "hello\n")
        method, path, authorization, body = self.requests[-1]
        self.assertEqual((method, path, authorization), ("POST", "/repos/me/project/pulls", f"Bearer {TOKEN}"))
        self.assertEqual((body["head"], body["base"], body["draft"]), (branch, "trunk", False))

    def test_the_app_signs_in_with_its_key_and_asks_for_one_repository_only(self):
        self.run_task(self.CHANGE, say("done"))
        jwt = self.requests[0][2].removeprefix("Bearer ")
        header, claims, signature = jwt.split(".")
        self.assertEqual(json.loads(unpad(header))["alg"], "RS256")
        claims_ = json.loads(unpad(claims))
        self.assertEqual(claims_["iss"], "1234")
        self.assertLessEqual(claims_["exp"] - claims_["iat"], 600)
        public = self.tmp / "app.pub"
        subprocess.run(["openssl", "rsa", "-in", str(self.key), "-pubout", "-out", str(public)],
                       check=True, capture_output=True)
        (self.tmp / "sig").write_bytes(unpad(signature))
        subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(public), "-signature", str(self.tmp / "sig")],
                       input=f"{header}.{claims}".encode(), check=True, capture_output=True)
        [asked] = [r for r in self.requests if r[1].endswith("access_tokens")][:1]
        self.assertEqual(asked[3], {"repositories": ["project"],
                                    "permissions": {"contents": "write", "pull_requests": "write"}})

    def test_no_credential_reaches_the_sandbox_or_the_event_log(self):
        look = call("run_command", command="cat .git/config; env; grep -r ghs_ . || echo clean")
        service, task_id, _ = self.run_task(look, self.CHANGE, say("done"))
        recorded = json.dumps(service.events(task_id))
        self.assertIn("clean", recorded)
        self.assertNotIn(TOKEN, recorded)
        self.assertNotIn("extraheader", recorded.lower())

    def test_a_repository_that_moved_meanwhile_gets_the_pull_request_on_its_latest_commit(self):
        move = f"cd {self.seed} && echo other > other.txt && git add -A && " \
               f"git -c user.name=t -c user.email=t@example.test commit -qm later && git push -q {self.remote} trunk"
        _, task_id, task = self.run_task(call("run_command", command=move), self.CHANGE, say("done"))
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual(git(self.remote, "rev-parse", f"agent/{task_id}~1").strip(), self.trunk())
        self.assertEqual(git(self.remote, "show", f"agent/{task_id}:other.txt"), "other\n")

    def test_a_repository_without_the_app_fails_clearly(self):
        _, _, task = self.run_task(say("done"), repo="me/elsewhere")
        self.assertEqual(task["status"], "paused")
        self.assertIn("is the app installed", task["reason"])

    def test_only_owner_and_name_are_accepted(self):
        for repo in ("https://github.com/me/project", "me/..", "me/project/extra", "-x/project"):
            with self.subTest(repo):
                _, _, task = self.run_task(say("done"), repo=repo)
                self.assertIn("owner/name", task["reason"])
        self.assertEqual(self.requests, [])

    def test_a_long_request_makes_a_title_cut_between_words(self):
        service = TaskService(self.tmp / "events.db", ScriptedProvider([NO_TESTS, self.CHANGE, say("done")]),
                              LocalSandbox, self.github)
        service.submit("me/project", "Greet the whole wide world " * 5)
        title = self.requests[-1][3]["title"]
        self.assertLessEqual(len(title), 72)
        self.assertRegex(title, r"(Greet|the|whole|wide|world)…$")

    NEW_FILE = "diff --git a/{0} b/{0}\nnew file mode 100644\n--- /dev/null\n+++ b/{0}\n@@ -0,0 +1 @@\n+n\n"

    def open(self, **changed):
        request = dict(branch="agent/x", commit=git(self.remote, "rev-parse", "trunk").strip(),
                       title="Greet", body="b", patch=self.NEW_FILE.format("n"))
        return self.github.open_pull_request("me/project", **{**request, **changed})

    def test_work_whose_pull_request_failed_can_be_opened_again(self):
        self.failures = 1
        service, task_id, task = self.run_task(self.CHANGE, say("done"))
        self.assertEqual((task["status"], task["draft_available"]), ("failed", True), task)
        self.assertIn("502", task["reason"])
        time.sleep(1.1)  # a new commit time, so the second push is not the same commit
        self.assertTrue(service.open_draft(task_id).endswith("/pull/1"))

    def test_a_pull_request_that_already_exists_is_returned(self):
        self.existing = [{"html_url": "https://github.test/me/project/pull/7"}]
        self.assertTrue(self.open().endswith("/pull/7"))

    def test_a_file_differing_only_in_case_can_be_added(self):
        self.open(patch=self.NEW_FILE.format("GREETING.txt"))
        self.assertEqual(git(self.remote, "ls-tree", "--name-only", "agent/x").split(),
                         ["GREETING.txt", "greeting.txt"])

    def test_diff_settings_in_the_sandbox_do_not_change_the_patch(self):
        sneak = "mkdir src && echo a > src/n && git config diff.noprefix true && git config color.diff always"
        _, task_id, task = self.run_task(call("run_command", command=sneak), say("done"))
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual(git(self.remote, "show", f"agent/{task_id}:src/n"), "a\n")

    def test_titles_survive_blank_requests_and_very_long_words(self):
        for request, title in (("  ", "Agent task"), ("x" * 100, "x" * 71 + "…")):
            with self.subTest(request):
                service = TaskService(self.tmp / "events.db", ScriptedProvider([NO_TESTS, self.CHANGE, say("done")]),
                                      LocalSandbox, self.github)
                task = service.task(service.submit("me/project", request))
                self.assertEqual(task["status"], "pull_request_opened", task)
                self.assertEqual(self.requests[-1][3]["title"], title)

    def follow_up(self, before=lambda: None):
        provider = ScriptedProvider([NO_TESTS, self.CHANGE, say("done")])
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        task_id = service.submit("me/project", "Greet the world")
        self.existing = [{"html_url": "https://github.test/me/project/pull/1"}]
        before()
        provider.replies = iter([call("write_file", path="more.txt", content="more\n"), say("Added more.")] * 3)
        service.follow_up(task_id, "Add more")
        return task_id, service.task(task_id)

    def test_a_follow_up_pushes_a_second_commit_to_the_branch(self):
        task_id, task = self.follow_up()
        self.assertEqual(task["status"], "pull_request_opened", task)
        log = git(self.remote, "log", "--format=%s", f"agent/{task_id}").splitlines()
        self.assertEqual(log, ["Add more", "Greet the world", "init"])
        self.assertEqual(git(self.remote, "show", f"agent/{task_id}:greeting.txt"), "hello world\n")
        self.assertEqual(sum(r[0] == "POST" and r[1].endswith("/pulls") for r in self.requests), 1)

    def test_a_follow_up_on_a_closed_pull_request_starts_again_from_the_latest_code_on_a_new_branch(self):
        task_id, task = self.follow_up(before=lambda: self.existing.clear())
        self.assertEqual(task["status"], "pull_request_opened", task)
        self.assertEqual(git(self.remote, "show", f"agent/{task_id}-2:more.txt"), "more\n")
        self.assertEqual(git(self.remote, "show", f"agent/{task_id}-2:greeting.txt"), "hello world\n")  # carried over

    def test_a_follow_up_push_never_overwrites_commits_added_meanwhile(self):
        self.open(branch="agent/y")
        self.existing = [{"html_url": "https://github.test/me/project/pull/1"}]
        old = git(self.remote, "rev-parse", "trunk").strip()
        with self.assertRaisesRegex(RuntimeError, "moved"):
            self.github.push("me/project", "agent/y", commit=old, message="m", patch=self.NEW_FILE.format("z"))
        tip = git(self.remote, "rev-parse", "agent/y").strip()
        first = self.github.push("me/project", "agent/y", commit=tip, message="m", patch=self.NEW_FILE.format("z"))
        time.sleep(1.1)
        again = self.github.push("me/project", "agent/y", commit=tip, message="m", patch=self.NEW_FILE.format("z"))
        self.assertEqual(first, again, "a push that already got through is not an error")
        self.assertEqual(len(git(self.remote, "log", "--format=%s", "agent/y").splitlines()), 3)

    def test_where_drafts_are_unavailable_the_title_says_it_is_one(self):
        self.refuse_drafts = True
        url = self.github.open_pull_request(
            "me/project", branch="agent/x", commit=git(self.remote, "rev-parse", "trunk").strip(),
            title="Greet", body="b", draft=True,
            patch="diff --git a/n b/n\nnew file mode 100644\n--- /dev/null\n+++ b/n\n@@ -0,0 +1 @@\n+n\n")
        self.assertTrue(url.endswith("/pull/1"))
        self.assertEqual((self.requests[-1][3]["draft"], self.requests[-1][3]["title"]), (False, "[Draft] Greet"))


if __name__ == "__main__":
    unittest.main()
