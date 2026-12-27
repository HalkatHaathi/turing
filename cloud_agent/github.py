"""The real GitHub: everything that needs a credential happens here, on the Host."""
import base64
import copy
import json
import os
import threading
import pathlib
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager, suppress

from . import insights, reading
from .loop import NeedsPerson
from .provider import _NoRedirect

_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/(?!\.\.?$)[A-Za-z0-9_.-]+")
AUTHOR = ("cloud-agent", "cloud-agent@example.invalid")
TIMEOUT = 600
MAX_BODY = 60000  # GitHub refuses bodies over 65536 characters


MERGE_MESSAGE = "Merge the default branch into this Track (cloud-agent)"


def _number(pr):
    return pr.get("number") or int(re.search(r"/pull/(\d+)", pr["html_url"]).group(1))


class _Refused(RuntimeError):
    def __init__(self, status, message):
        super().__init__(f"GitHub answered {status}: {message}")
        self.status = status


class Reconnect(NeedsPerson):
    """GitHub no longer accepts this person's token (or the Host has none): signing in again fixes it."""


class GitHub:
    """GitHub as one person: every call uses the token that person's sign-in left (see `as_`)."""

    def __init__(self, tokens, api_url="https://api.github.com", git_url="https://github.com", copies=None):
        self.tokens, self.login = tokens, None
        self.api_url, self.git_url = api_url.rstrip("/"), git_url.rstrip("/")
        self.opener = urllib.request.build_opener(_NoRedirect)
        # where the Repository copies live: one bare repository each, holding no credential
        self.copies = os.path.abspath(copies) if copies else tempfile.mkdtemp(prefix="cloud-agent-repos-")
        self._locks, self._locking, self._seen = {}, threading.Lock(), {}

    def as_(self, login):
        """The same Host's GitHub, acting as this person: copies and locks are shared, the token is theirs."""
        view = copy.copy(self)
        view.login = login
        return view

    def copy(self, repo, branch=None):
        """{path, commit, branch, stale} of the Host's copy of the default branch, brought up to date.

        When GitHub cannot be reached, what the copy already holds is returned, with stale saying how old it is."""
        token = self._token(repo)
        try:
            # the copy is shared, so each person's own token must be able to read the repository first
            self._api("GET", f"/repos/{repo}", token)
            return self._sync(repo, token, branch)
        except (OSError, RuntimeError) as error:
            path = self._path(repo)
            head = os.path.join(path, "HEAD")
            if isinstance(error, _Refused) and error.status < 500 or not os.path.isfile(head):
                raise
            branch = self._local(path, "symbolic-ref", "--short", "HEAD")
            return {"path": path, "branch": branch, "commit": self._local(path, "rev-parse", f"refs/heads/{branch}"),
                    "stale": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(head)))}

    def repositories(self, query=""):
        """The full names of the repositories this person owns, collaborates on or reaches through an organisation."""
        found = self._pages("/user/repos?affiliation=owner,collaborator,organization_member&sort=updated",
                            self._token())
        names = [r["full_name"] for r in found if query.lower() in r["full_name"].lower()]
        return sorted(names, key=str.lower)

    def readable(self, repo):
        """Whether this person's token can read the repository (remembered for a minute)."""
        if not _REPO.fullmatch(repo):
            return False
        key = (self.login, repo.lower())
        if self._seen.get(key, 0) > time.time():
            return True
        try:
            self._api("GET", f"/repos/{repo}", self._token())
        except (_Refused, Reconnect):
            return False
        self._seen[key] = time.time() + 60
        return True

    def unreachable(self, repos):
        """Those of the repositories this person's token cannot read."""
        self._token()  # a person with no token is told to sign in, not that every repository is unreadable
        return [repo for repo in repos if not self.readable(repo)]

    def branches(self, repo):
        """{default, branches}: what is pushed to GitHub now, without the default one, which needs no choosing."""
        token = self._token(repo)
        default = self._api("GET", f"/repos/{repo}", token)["default_branch"]
        names = [b["name"] for b in self._pages(f"/repos/{repo}/branches", token)]
        return {"default": default, "branches": sorted((n for n in names if n != default), key=str.lower)}

    def _pages(self, path, credential, key=None):
        found = []
        for page in range(1, 11):  # shortcut: the first 1,000; a longer list wants a search box that asks GitHub
            answer = self._api("GET", f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}", credential)
            answer = answer[key] if key else answer
            found += answer
            if len(answer) < 100:
                break
        return found

    def graph(self, repo, branches):
        """{default, lines} for the branches on GitHub, whoever made them."""
        token = self._token(repo)
        found = self._sync(repo, token)
        path, url = found["path"], f"{self.git_url}/{repo}.git"
        there = [line.split("\t")[1].removeprefix("refs/heads/")
                 for line in self._git(token, None, "ls-remote", "--heads", "--", url).splitlines()]
        # shortcut: 60 branches, those that matter to this Task first; a busier repository wants a way to choose
        first = [found["branch"], *branches]
        shown = sorted(there, key=lambda n: (n not in first, not n.startswith("agent/"), n.lower()))[:60]
        # shortcut: 100 commits a branch, so one that left the default branch longer ago looks unconnected
        self._git(token, path, "fetch", "-q", "--depth", "100", "--", url,
                  *[f"+refs/heads/{n}:refs/heads/{n}" for n in shown])
        return {"default": found["branch"], "lines": reading.graph(path, [f"refs/heads/{n}" for n in shown])}

    def _path(self, repo):
        if not _REPO.fullmatch(repo):
            raise ValueError(f"name the repository as owner/name, not {repo!r}")
        return os.path.join(self.copies, f"{repo}.git")

    def _local(self, path, *args):
        return self._git("", path, *args)

    def _sync(self, repo, token, branch=None):
        """Fetch into the copy whatever is new on the branch (the default one if none is named)."""
        path, url = self._path(repo), f"{self.git_url}/{repo}.git"
        with self._locking:
            lock = self._locks.setdefault(repo.lower(), threading.Lock())
        with lock:
            if not os.path.isdir(path):
                os.makedirs(path, mode=0o700)
                self._local(path, "init", "-q", "--bare")
            wanted = f"refs/heads/{branch}" if branch else "HEAD"
            listed = self._git(token, None, "ls-remote", "--symref", "--", url, wanted)
            commit = re.search(rf"^([0-9a-f]{{40,}})\t{re.escape(wanted)}$", listed, re.M)
            if not commit:
                raise RuntimeError(f"{repo} has no {branch or 'default branch'}")
            commit = commit.group(1)
            name = branch or re.search(r"^ref: refs/heads/(\S+)\tHEAD$", listed, re.M).group(1)
            # shortcut: 100 commits, as a large repository's whole history outlasts TIMEOUT; a pull request
            # branch longer than that, or an agent needing older history, wants a deeper copy
            have = subprocess.run(["git", "-C", path, "cat-file", "-e", f"{commit}^{{commit}}"], capture_output=True)
            if have.returncode:
                self._git(token, path, "fetch", "-q", "--depth", "100", "--", url, f"refs/heads/{name}")
            self._local(path, "update-ref", f"refs/heads/{name}", commit)
            if not branch:
                self._local(path, "symbolic-ref", "HEAD", f"refs/heads/{name}")
            os.utime(os.path.join(path, "HEAD"))  # when GitHub was last heard from
        return {"path": path, "commit": commit, "branch": name, "stale": None}

    @contextmanager
    def checkout(self, repo, branch=None, base=None):
        """A clone of the default branch, or of a pull request's branch, holding no credential."""
        token = self._token(repo)
        if branch and not self._open_pull_request_for(repo, branch, token):
            raise ValueError(f"the pull request for {branch} is no longer open")
        found = self._sync(repo, token, branch or base)
        with tempfile.TemporaryDirectory() as tmp:
            # from the copy, so only what is new crossed the network
            self._local(None, "clone", "-q", "--branch", found["branch"], "--", pathlib.Path(found["path"]).as_uri(), tmp)
            self._local(tmp, "remote", "set-url", "origin", f"{self.git_url}/{repo}.git")
            yield tmp

    def open_pull_request(self, repo, branch, commit, title, body, patch, draft=False, base=None, merged=None):
        """Apply the patch to the commit the work started from, push it as a branch and open a pull request."""
        token = self._token(repo)
        base = base or self._api("GET", f"/repos/{repo}", token)["default_branch"]
        with self._commit(repo, token, commit, title, patch, merged) as (clone, new):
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

    def mark_ready(self, repo, branch):
        """Take the open pull request of a branch out of draft; return its URL."""
        token = self._token(repo)
        pr, state = self._find_pull_request(repo, branch, token)
        if state != "open":
            raise ValueError(f"the pull request for {branch} is no longer open")
        if pr.get("draft"):  # only GraphQL can do this
            answer = self._api("POST", "/graphql", token, {
                "query": "mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id}){clientMutationId}}",
                "variables": {"id": pr["node_id"]}})
            if answer.get("errors"):
                raise ValueError(f"GitHub did not mark it ready: {answer['errors'][0].get('message', '')[:200]}")
        elif pr.get("title", "").startswith("[Draft] "):  # where the plan has no drafts, the title says so
            self._api("PATCH", f"/repos/{repo}/pulls/{_number(pr)}", token, {"title": pr["title"][len("[Draft] "):]})
        return pr["html_url"]

    def merge_default(self, repo, branch):
        """Have GitHub merge the default branch into a branch. Return (state, default branch, commit): state is
        "current", "merged", or "conflict" with the default branch's commit, which is then in the Host's copy."""
        token = self._token(repo)
        default = self._api("GET", f"/repos/{repo}", token)["default_branch"]
        try:
            made = self._api("POST", f"/repos/{repo}/merges", token,
                             {"base": branch, "head": default, "commit_message": MERGE_MESSAGE})
        except _Refused as refused:
            if refused.status != 409:
                raise
            return "conflict", default, self._sync(repo, token)["commit"]
        return ("merged" if made else "current"), default, None

    def head(self, repo, branch=None):
        """The commit the default branch, or the named one, is at now."""
        token = self._token(repo)
        name = branch or self._api("GET", f"/repos/{repo}", token)["default_branch"]
        return self._api("GET", f"/repos/{repo}/branches/{urllib.parse.quote(name, safe='')}", token)["commit"]["sha"]

    def pull_request_info(self, repo, branch):
        """{state, private, comments} of the pull request for a branch: state is open, merged, closed or None."""
        token = self._token(repo)
        private = bool(self._api("GET", f"/repos/{repo}", token).get("private"))
        pr, state = self._find_pull_request(repo, branch, token)
        if not pr:
            return {"state": None, "private": private, "comments": []}
        number = _number(pr)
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

    def pull_request_state(self, repo, branch):
        """{state, human_commits} of the pull request for a branch: state is open, merged, closed or None, and
        human_commits counts, once it has ended, the commits on it that the agent did not make."""
        token = self._token(repo)
        pr, state = self._find_pull_request(repo, branch, token)
        if state not in ("merged", "closed"):
            return {"state": state, "human_commits": 0}
        commits = self._api("GET", f"/repos/{repo}/pulls/{_number(pr)}/commits?per_page=100", token)
        return {"state": state, "human_commits": sum(
            ((c.get("commit") or {}).get("author") or {}).get("email") != AUTHOR[1]
            and (c.get("commit") or {}).get("message") != MERGE_MESSAGE for c in commits)}

    def _find_pull_request(self, repo, branch, token):
        """(the pull request of a branch, its state), or (None, None)."""
        head = urllib.parse.quote(f"{repo.split('/')[0]}:{branch}", safe="")
        found = self._api("GET", f"/repos/{repo}/pulls?head={head}&state=all", token)
        if not found:
            return None, None
        pr = next((p for p in found if p.get("state", "open") == "open"), found[0])
        return pr, "open" if pr.get("state", "open") == "open" else "merged" if pr.get("merged_at") else "closed"

    def relate(self, repo, url, others, heading="Related pull requests"):
        """List other pull requests in this one's description, replacing an earlier list under the same heading."""
        token = self._token(repo)
        number = re.search(r"/pull/(\d+)", url).group(1)
        body = self._api("GET", f"/repos/{repo}/pulls/{number}", token).get("body") or ""
        body = body.split(f"\n\n## {heading}")[0]
        body += f"\n\n## {heading}\n" + "\n".join(f"- {other}" for other in others)
        self._api("PATCH", f"/repos/{repo}/pulls/{number}", token, {"body": body[:MAX_BODY]})

    def push(self, repo, branch, commit, message, patch):
        """Add the patch as one commit on top of `commit`, the tip of an open pull request's branch."""
        token = self._token(repo)
        url = self._open_pull_request_for(repo, branch, token)
        if not url:
            raise RuntimeError(f"the pull request for {branch} is no longer open")
        self._add(repo, token, branch, commit, message, patch)
        return url

    def commit_to(self, repo, branch, commit, message, patch, merged=None):
        """The same onto a branch the person chose, with or without a pull request of its own."""
        token = self._token(repo)
        self._add(repo, token, branch, commit, message, patch, merged)
        return (self._open_pull_request_for(repo, branch, token)
                or f"{self.git_url}/{repo}/tree/{urllib.parse.quote(branch)}")

    def _add(self, repo, token, branch, commit, message, patch, merged=None):
        with self._commit(repo, token, commit, message, patch, merged) as (clone, new):
            tip = self._git(token, clone, "rev-parse", f"origin/{branch}")
            if tip != commit:
                same = self._git(token, clone, "rev-parse", f"{tip}^", f"{tip}^{{tree}}")
                if same == self._git(token, clone, "rev-parse", f"{new}^", f"{new}^{{tree}}"):
                    return  # an earlier attempt got through before it could be recorded
                raise RuntimeError(f"{branch} has moved since this work began; send the follow-up again")
            # not forced: commits that other people add are never overwritten
            self._git(token, clone, "push", "-q", "origin", f"{new}:refs/heads/{branch}")

    @contextmanager
    def _commit(self, repo, token, parent, message, patch, merged=None):
        """A scratch clone holding a new commit of the patch on top of parent; with `merged`, a merge of the two."""
        with tempfile.TemporaryDirectory() as tmp:
            clone = os.path.join(tmp, "repo")
            # the patch goes into the index only: none of the repository's files are written on the Host,
            # whose filesystem may not tell apart names the repository does
            self._clone(repo, token, clone, "--no-checkout", "--filter=blob:none")
            self._git(token, clone, "read-tree", parent)
            if patch:  # a merge may keep this side whole
                self._git(token, clone, "apply", "--cached", "--binary", "--whitespace=nowarn",
                          input=patch.encode("utf-8", "surrogateescape"))
            tree = self._git(token, clone, "write-tree")
            second = ["-p", merged] if merged else []
            yield clone, self._git(token, clone, "commit-tree", tree, "-p", parent, *second, "-m", message)

    def _open_pull_request_for(self, repo, branch, token):
        head = urllib.parse.quote(f"{repo.split('/')[0]}:{branch}", safe="")
        for found in self._api("GET", f"/repos/{repo}/pulls?head={head}&state=open", token):
            return found["html_url"]
        return None

    def _token(self, repo=None):
        """This person's token; a name that is not owner/name is refused before any call is made."""
        if repo is not None and not _REPO.fullmatch(repo):
            raise ValueError(f"name the repository as owner/name, not {repo!r}")
        token = self.tokens.get(self.login) if self.login else None
        if not token:
            raise Reconnect("reconnect GitHub: sign in again to let the agent work with your repositories")
        return token

    def _api(self, method, path, credential, body=None):
        with insights.timed("github", f"api_{method.lower()}"):
            return self._api_call(method, path, credential, body)

    def _api_call(self, method, path, credential, body=None):
        request = urllib.request.Request(
            self.api_url + path, None if body is None else json.dumps(body).encode(), method=method,
            headers={"Authorization": f"Bearer {credential}", "Accept": "application/vnd.github+json",
                     "Content-Type": "application/json", "User-Agent": "cloud-agent",
                     "X-GitHub-Api-Version": "2022-11-28"})
        try:
            with self.opener.open(request, timeout=60) as response:
                return json.loads(response.read() or "null")  # some answers have no body
        except urllib.error.HTTPError as error:
            with error:
                detail = error.read().decode(errors="replace").replace(credential, "[credential]")
            if error.code == 401:
                raise Reconnect("reconnect GitHub: it no longer accepts your sign-in") from None
            raise _Refused(error.code, detail[:1000]) from None

    def _clone(self, repo, token, target, *options):
        self._git(token, None, "clone", "-q", *options, "--", f"{self.git_url}/{repo}.git", target)

    def _git(self, token, cwd, *args, input=None):
        with insights.timed("github", f"git_{args[0]}"):
            return self._git_call(token, cwd, *args, input=input)

    def _git_call(self, token, cwd, *args, input=None):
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
            detail = done.stderr.decode(errors="replace").replace(basic, "[token]")
            detail = detail.replace(token, "[token]") if token else detail
            if re.search(r"Authentication failed|error: 401", detail):
                raise Reconnect("reconnect GitHub: it no longer accepts your sign-in")
            raise RuntimeError(f"git {args[0]} failed: {detail.strip()[-1500:]}")
        return done.stdout.decode(errors="replace").strip()
