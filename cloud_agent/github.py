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

    @contextmanager
    def checkout(self, repo):
        """A clone of the repository's default branch, holding no credential."""
        token = self._token(repo)
        with tempfile.TemporaryDirectory() as tmp:
            self._clone(repo, token, tmp)
            yield tmp

    def open_pull_request(self, repo, branch, commit, title, body, patch, draft=False):
        """Apply the patch to the commit the work started from, push it as a branch and open a pull request."""
        token = self._token(repo)
        base = self._api("GET", f"/repos/{repo}", token)["default_branch"]
        with tempfile.TemporaryDirectory() as tmp:
            clone = os.path.join(tmp, "repo")
            # the patch goes into the index only: none of the repository's files are written on the Host,
            # whose filesystem may not tell apart names the repository does
            self._clone(repo, token, clone, "--no-checkout")
            self._git(token, clone, "read-tree", commit)
            self._git(token, clone, "apply", "--cached", "--binary", "--whitespace=nowarn",
                      input=patch.encode("utf-8", "surrogateescape"))
            tree = self._git(token, clone, "write-tree")
            new = self._git(token, clone, "commit-tree", tree, "-p", commit, "-m", title)
            # forced, since an earlier attempt may have left this Task's own branch behind
            self._git(token, clone, "push", "-q", "--force", "origin", f"{new}:refs/heads/{branch}")
        request = {"title": title, "head": branch, "base": base, "body": body[:MAX_BODY], "draft": draft}
        try:
            return self._api("POST", f"/repos/{repo}/pulls", token, request)["html_url"]
        except _Refused as refused:
            if refused.status == 422 and "already exists" in str(refused):
                # an earlier attempt got through and only its answer was lost
                head = urllib.parse.quote(f"{repo.split('/')[0]}:{branch}", safe="")
                for found in self._api("GET", f"/repos/{repo}/pulls?head={head}&state=open", token):
                    return found["html_url"]
            # some plans have no draft pull requests
            if not (draft and refused.status == 422 and "draft" in str(refused).lower()):
                raise
            request.update(draft=False, title=f"[Draft] {title}")
            return self._api("POST", f"/repos/{repo}/pulls", token, request)["html_url"]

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
