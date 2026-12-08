"""The real GitHub: everything that needs a credential happens here, on the Host."""
import base64
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager

from .provider import _NoRedirect

_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/(?!\.\.?$)[A-Za-z0-9_.-]+")
AUTHOR = ("cloud-agent", "cloud-agent@example.invalid")
TIMEOUT = 600
MAX_BODY = 60000  # GitHub refuses bodies over 65536 characters


class _Refused(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"GitHub answered {status}: {message}")
        self.status = status


class GitHubApp:
    def __init__(self, app_id, key_path, api_url="https://api.github.com", git_url="https://github.com"):
        if not os.path.isfile(key_path):
            raise ValueError(f"no GitHub App private key at {key_path}")
        self.app_id, self.key_path = str(app_id), str(key_path)
        self.api_url, self.git_url = api_url.rstrip("/"), git_url.rstrip("/")
        self.opener = urllib.request.build_opener(_NoRedirect)

    def missing_installations(self, repos):
        """Those of the repositories that the App is not installed on."""
        jwt = self._jwt()
        missing = []
        for repo in repos:
            if not _REPO.fullmatch(repo):
                raise ValueError(f"name the repository as owner/name, not {repo!r}")
            try:
                self._api("GET", f"/repos/{repo}/installation", jwt)
            except _Refused as refused:
                if refused.status != 404:
                    raise
                missing.append(repo)
        return missing

    @contextmanager
    def checkout(self, repo, branch=None):
        """A clone of the default branch, or of a pull request's branch, holding no credential."""
        token = self._token(repo)
        if branch and not self._open_pull_request_for(repo, branch, token):
            raise ValueError(f"the pull request for {branch} is no longer open")
        with tempfile.TemporaryDirectory() as tmp:
            self._clone(repo, token, tmp, *(["--branch", branch] if branch else []))
            yield tmp

    def open_pull_request(self, repo, branch, commit, title, body, patch, draft=False):
        """Apply the patch to the commit the work started from, push it as a branch and open a pull request."""
        token = self._token(repo)
        base = self._api("GET", f"/repos/{repo}", token)["default_branch"]
        with self._commit(repo, token, commit, title, patch) as (clone, new):
            # forced, since an earlier attempt may have left this Task's own branch behind
            self._git(token, clone, "push", "-q", "--force", "origin", f"{new}:refs/heads/{branch}")
        request = {"title": title, "head": branch, "base": base, "body": body[:MAX_BODY], "draft": draft}
        try:
            return self._api("POST", f"/repos/{repo}/pulls", token, request)["html_url"]
        except _Refused as refused:
            if refused.status == 422 and "already exists" in str(refused):
                # an earlier attempt got through and only its answer was lost
                found = self._open_pull_request_for(repo, branch, token)
                if found:
                    return found
            # some plans have no draft pull requests
            if not (draft and refused.status == 422 and "draft" in str(refused).lower()):
                raise
            request.update(draft=False, title=f"[Draft] {title}")
            return self._api("POST", f"/repos/{repo}/pulls", token, request)["html_url"]

    def head(self, repo):
        """The commit the default branch is at now."""
        token = self._token(repo)
        default = self._api("GET", f"/repos/{repo}", token)["default_branch"]
        return self._api("GET", f"/repos/{repo}/branches/{urllib.parse.quote(default, safe='')}", token)["commit"]["sha"]

    def pull_request_info(self, repo, branch):
        """{state, private, comments} of the pull request for a branch: state is open, merged, closed or None."""
        token = self._token(repo)
        private = bool(self._api("GET", f"/repos/{repo}", token).get("private"))
        head = urllib.parse.quote(f"{repo.split('/')[0]}:{branch}", safe="")
        found = self._api("GET", f"/repos/{repo}/pulls?head={head}&state=all", token)
        if not found:
            return {"state": None, "private": private, "comments": []}
        pr = next((p for p in found if p.get("state", "open") == "open"), found[0])
        state = "open" if pr.get("state", "open") == "open" else "merged" if pr.get("merged_at") else "closed"
        number = pr.get("number") or int(re.search(r"/pull/(\d+)", pr["html_url"]).group(1))
        comments = []

        def read(kind, path):
            try:
                for c in self._api("GET", path, token):
                    user = c.get("user") or {}
                    if (c.get("body") or "").strip():
                        comments.append({"kind": kind, "author": user.get("login", "unknown"), "text": c["body"],
                                         "association": c.get("author_association", "NONE"),
                                         "bot": user.get("type") == "Bot" or user.get("login", "").endswith("[bot]")})
            except _Refused:  # the comments are help for the agent, not something the work depends on
                return []
            return None

        read("conversation", f"/repos/{repo}/issues/{number}/comments")
        read("review", f"/repos/{repo}/pulls/{number}/comments")
        read("review", f"/repos/{repo}/pulls/{number}/reviews")
        try:
            for commit in self._api("GET", f"/repos/{repo}/pulls/{number}/commits", token)[:20]:
                read("commit", f"/repos/{repo}/commits/{commit['sha']}/comments")
        except _Refused:
            pass
        return {"state": state, "private": private, "comments": comments}

    def relate(self, repo, url, others):
        """List the other pull requests of one Task in this one's description, replacing an earlier list."""
        token = self._token(repo)
        number = re.search(r"/pull/(\d+)", url).group(1)
        body = self._api("GET", f"/repos/{repo}/pulls/{number}", token).get("body") or ""
        body = body.split("\n\n## Related pull requests")[0]
        body += "\n\n## Related pull requests\n" + "\n".join(f"- {other}" for other in others)
        self._api("PATCH", f"/repos/{repo}/pulls/{number}", token, {"body": body[:MAX_BODY]})

    def push(self, repo, branch, commit, message, patch):
        """Add the patch as one commit on top of `commit`, the tip of an open pull request's branch."""
        token = self._token(repo)
        url = self._open_pull_request_for(repo, branch, token)
        if not url:
            raise RuntimeError(f"the pull request for {branch} is no longer open")
        with self._commit(repo, token, commit, message, patch) as (clone, new):
            tip = self._git(token, clone, "rev-parse", f"origin/{branch}")
            if tip != commit:
                same = self._git(token, clone, "rev-parse", f"{tip}^", f"{tip}^{{tree}}")
                if same == self._git(token, clone, "rev-parse", f"{new}^", f"{new}^{{tree}}"):
                    return url  # an earlier attempt got through before it could be recorded
                raise RuntimeError(f"{branch} has moved since this work began; send the follow-up again")
            # not forced: commits that other people add are never overwritten
            self._git(token, clone, "push", "-q", "origin", f"{new}:refs/heads/{branch}")
        return url

    @contextmanager
    def _commit(self, repo, token, parent, message, patch):
        """A scratch clone holding a new commit of the patch on top of parent."""
        with tempfile.TemporaryDirectory() as tmp:
            clone = os.path.join(tmp, "repo")
            # the patch goes into the index only: none of the repository's files are written on the Host,
            # whose filesystem may not tell apart names the repository does
            self._clone(repo, token, clone, "--no-checkout")
            self._git(token, clone, "read-tree", parent)
            self._git(token, clone, "apply", "--cached", "--binary", "--whitespace=nowarn",
                      input=patch.encode("utf-8", "surrogateescape"))
            tree = self._git(token, clone, "write-tree")
            yield clone, self._git(token, clone, "commit-tree", tree, "-p", parent, "-m", message)

    def _open_pull_request_for(self, repo, branch, token):
        head = urllib.parse.quote(f"{repo.split('/')[0]}:{branch}", safe="")
        for found in self._api("GET", f"/repos/{repo}/pulls?head={head}&state=open", token):
            return found["html_url"]
        return None

    def _token(self, repo):
        """A short-lived token that works on this one repository."""
        if not _REPO.fullmatch(repo):
            raise ValueError(f"name the repository as owner/name, not {repo!r}")
        jwt = self._jwt()
        try:
            installation = self._api("GET", f"/repos/{repo}/installation", jwt)["id"]
        except _Refused as refused:
            if refused.status != 404:
                raise
            raise RuntimeError(f"GitHub knows no installation for {repo}: is the app installed on it?") from None
        return self._api("POST", f"/app/installations/{installation}/access_tokens", jwt,
                         {"repositories": [repo.split("/")[1]],
                          "permissions": {"contents": "write", "pull_requests": "write"}})["token"]

    def _jwt(self):
        now = int(time.time())
        signed = ".".join(_encode(json.dumps(part).encode()) for part in (
            {"alg": "RS256", "typ": "JWT"},
            # issued a little in the past, in case this clock runs ahead of GitHub's
            {"iat": now - 60, "exp": now + 540, "iss": self.app_id}))
        # openssl does the signing, which saves a cryptography package
        done = subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key_path],
                              input=signed.encode(), capture_output=True, timeout=30)
        if done.returncode:
            raise RuntimeError(f"could not sign with {self.key_path}: is it the app's private key?")
        return f"{signed}.{_encode(done.stdout)}"

    def _api(self, method, path, credential, body=None):
        request = urllib.request.Request(
            self.api_url + path, None if body is None else json.dumps(body).encode(), method=method,
            headers={"Authorization": f"Bearer {credential}", "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json", "User-Agent": "cloud-agent",
                     "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with self.opener.open(request, timeout=60) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                detail = error.read().decode(errors="replace").replace(credential, "[credential]")
            raise _Refused(error.code, detail[:1000]) from None

    def _clone(self, repo, token, target, *options):
        self._git(token, None, "clone", "-q", *options, "--", f"{self.git_url}/{repo}.git", target)

    def _git(self, token, cwd, *args, input=None):
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env = {
            "PATH": os.environ["PATH"], "HOME": os.devnull, "GIT_TERMINAL_PROMPT": "0",
            # none of the Host owner's git settings, hooks or credential helpers apply
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_AUTHOR_NAME": AUTHOR[0], "GIT_AUTHOR_EMAIL": AUTHOR[1],
            "GIT_COMMITTER_NAME": AUTHOR[0], "GIT_COMMITTER_EMAIL": AUTHOR[1],
            # passed through the environment: not visible in the process list, never saved in the clone
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"http.{self.git_url}/.extraheader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
        }
        done = subprocess.run(["git", *args], cwd=cwd, env=env, input=input, capture_output=True, timeout=TIMEOUT)
        if done.returncode:
            detail = done.stderr.decode(errors="replace").replace(token, "[token]").replace(basic, "[token]")
            raise RuntimeError(f"git {args[0]} failed: {detail.strip()[-1500:]}")
        return done.stdout.decode(errors="replace").strip()


def _encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()
