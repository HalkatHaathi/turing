"""Submit a Task. For owner/name on GitHub a real pull request is opened; for a local
git repository the pull request is only recorded. Tasks interrupted earlier are finished first."""
import argparse
import copy
import json
import threading
import os
import secrets

from . import auth, failures, insights, qdrant
from .alerts import HOOK, Alerts
from .otlp import Exporter
from .prices import Prices
from .people import People
from .connectors import Registry
from .context import Context, LocalEmbedder
from .docker_sandbox import DockerSandbox
from .fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from .github import GitHub
from .providers import ProviderStore
from .risky import RiskyList
from .provider import AnthropicProvider, OpenAIProvider, read_env
from .service import TaskService

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def main():
    parser = argparse.ArgumentParser(prog="cloud_agent", description=__doc__)
    parser.add_argument("repo", nargs="?", help="owner/name on GitHub, or the path of a local git repository")
    parser.add_argument("request", nargs="?", help="the Task in plain text")
    parser.add_argument("--resume", metavar="TASK", help="Continue a paused Task in a new Sandbox")
    parser.add_argument("--approve", metavar="TASK", help="allow the Risky command a Task is waiting to run")
    parser.add_argument("--reject", metavar="TASK", help="refuse the Risky command a Task is waiting to run")
    parser.add_argument("--follow-up", nargs=2, metavar=("TASK", "MESSAGE"),
                        help="ask for more commits on a Task's pull request (repositories on GitHub)")
    parser.add_argument("--script", help="JSON list of replies to use instead of a real model. With the "
                                         "local Sandbox its commands run on THIS machine: read it first.")
    parser.add_argument("--sandbox", choices=["docker", "local"], default="docker")
    parser.add_argument("--dev-login", action="store_true",
                        help="with --web, offer to sign in as made-up people (barnamoy, alice, jim), with no GitHub: "
                             "for trying the app on this machine only")
    parser.add_argument("--tasks-at-once", type=int, default=3, metavar="N",
                        help="how many Tasks work at once; the others queue (default 3)")
    parser.add_argument("--web", type=int, metavar="PORT",
                        help="serve the web app on this machine only; people sign in with GitHub (set GITHUB_CLIENT_ID "
                             "and GITHUB_CLIENT_SECRET) or, on a laptop, with --dev-login")
    parser.add_argument("--output-days", type=int, default=30, metavar="N",
                        help="remove a Task's saved long outputs N days after its last activity (default 30)")
    parser.add_argument("--output-task-mb", type=int, default=50, metavar="MB",
                        help="most disk one Task's saved outputs may take (default 50)")
    parser.add_argument("--output-host-mb", type=int, default=1000, metavar="MB",
                        help="most disk all saved outputs may take (default 1000)")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333", help="where Qdrant, the vector database for "
                        "Context items, answers (default: on this computer)")
    parser.add_argument("--public-url", metavar="URL", help="the address people reach this Host at (or PUBLIC_URL), for sign-in pages to return to; "
                        "default http://localhost:PORT")
    parser.add_argument("--host-owner", metavar="PERSON", help="who may replace or delete anybody's Context items "
                        "(the name Tailscale gives them, such as their email)")
    parser.add_argument("--rebuild-context", action="store_true",
                        help="empty Qdrant and index every Context item again (after changing the embedding model)")
    parser.add_argument("--start-qdrant", action="store_true",
                        help="run Qdrant in Docker (this pulls its image once), reachable from this computer only")
    parser.add_argument("--db", default="events.db", help="Event log file")
    parser.add_argument("--env-file", default=".env", help="where the Provider settings are")
    args = parser.parse_args()

    if args.script:
        with open(args.script) as file:
            provider = ScriptedProvider(json.load(file))
    elif args.sandbox == "local":
        parser.error("a real model needs isolation: use the docker Sandbox")
    else:
        settings = read_env(args.env_file)
        missing = [n for n in ("CLOUD_AGENT_API_KEY", "CLOUD_AGENT_MODEL") if not settings.get(n)]
        provider = None  # in the web app, people add their own
        if missing and not args.web:
            parser.error(f"set {' and '.join(missing)} in {args.env_file} (see .env.example)")
        if not missing:
            try:
                anthropic = settings.get("CLOUD_AGENT_PROVIDER") == "anthropic"
                provider = (AnthropicProvider if anthropic else OpenAIProvider)(
                    settings["CLOUD_AGENT_API_KEY"], settings["CLOUD_AGENT_MODEL"],
                    settings.get("CLOUD_AGENT_BASE_URL") or ("https://api.anthropic.com" if anthropic else DEFAULT_BASE_URL))
            except ValueError as error:
                parser.error(str(error))

    limits = {"output_days": args.output_days, "output_task_bytes": args.output_task_mb * 1_000_000,
              "output_host_bytes": args.output_host_mb * 1_000_000}
    if min(limits.values()) < 1:
        parser.error("the limits on saved outputs must be at least 1")
    if bool(args.repo) != bool(args.request):
        parser.error("give both a repository and a request, or neither")
    new_sandbox = DockerSandbox if args.sandbox == "docker" else LocalSandbox
    tokens = auth.Tokens(args.db)
    github = _GitHubs(f"{args.db}.repos", tokens)
    context = connectors = prices = alerts = exporter = None
    if args.web:
        insights.use(insights.open_store(args.db))
        env = read_env(args.env_file)
        public_url = (args.public_url or env.get("PUBLIC_URL") or f"http://localhost:{args.web}").rstrip("/")
        client_id, client_secret = env.get("GITHUB_CLIENT_ID"), env.get("GITHUB_CLIENT_SECRET")
        if not (client_id and client_secret) and not args.dev_login:
            parser.error(f"set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET in {args.env_file} (a GitHub OAuth App whose callback is "
                         f"{public_url}/auth/callback), or use --dev-login on this machine")
        bootstrap = [e for e in (env.get("BOOTSTRAP_EMAILS") or "").split(",") if e.strip()]
        if not bootstrap and args.dev_login:
            bootstrap = [auth.dev_email("barnamoy")]  # so the made-up people can be invited in turn
        if not bootstrap:
            parser.error(f"set BOOTSTRAP_EMAILS in {args.env_file} to the email of whoever may sign in first (before any Invite exists)")
        hook = (env.get("SLACK_ADMIN_WEBHOOK") or "").strip()
        if hook and not HOOK.fullmatch(hook):
            parser.error("SLACK_ADMIN_WEBHOOK must be a Slack incoming webhook address (https://hooks.slack.com/services/...)")
        seconds = env.get("ALERT_CHECK_SECONDS") or "60"
        if not seconds.isdigit() or int(seconds) < 10:
            parser.error("ALERT_CHECK_SECONDS must be a number of seconds, 10 or more")
        prices = Prices(args.db)
        if env.get("OTLP_ENDPOINT"):
            try:
                headers = dict(h.split("=", 1) for h in (env.get("OTLP_HEADERS") or "").split(",") if "=" in h)
                exporter = Exporter(insights.current(), env["OTLP_ENDPOINT"].strip(), {k.strip(): v.strip() for k, v in headers.items()})
            except ValueError as error:
                parser.error(str(error))
        alerts = Alerts(args.db, insights.current(), prices, hook or None, public_url, interval=int(seconds))
        admins = [e for e in (env.get("ADMIN_EMAILS") or "").split(",") if e.strip()]
        if not admins and args.dev_login:
            admins = [auth.dev_email("barnamoy")]  # a laptop's made-up people: so that the page can be tried
        sign_in = auth.GitHubSignIn(client_id, client_secret, f"{public_url}/auth/callback") if client_id and client_secret else None
        key_file = f"{args.db}.qdrant"  # the key Qdrant answers to; only this account may read it
        if not os.path.exists(key_file):
            with open(os.open(key_file, os.O_WRONLY | os.O_CREAT, 0o600), "w") as file:
                file.write(secrets.token_urlsafe(32))
        key = open(key_file).read().strip()
        if args.start_qdrant:
            qdrant.start(key, storage=os.path.abspath(f"{args.db}.qdrant-data"))
        context = Context(args.db, LocalEmbedder(), qdrant.Qdrant(args.qdrant_url, key), owner=args.host_owner)
        if args.rebuild_context:
            context.rebuild()
        connectors = Registry(args.db, owner=args.host_owner)
    try:
        if args.repo:
            github.of(args.repo)
        service = TaskService(args.db, provider, new_sandbox, github, max_running=args.tasks_at_once,
                              providers=ProviderStore(args.db) if args.web else None,
                              risky=RiskyList(args.db) if args.web else None,
                              keep=bool(args.web), output_limits=limits, context=context,
                              connectors=connectors, prices=prices, alerts=alerts, exporter=exporter)  # the editor needs a kept Sandbox
        if args.web:
            from . import web
            people = People(f"{args.db}.people", bootstrap, admins)
            alerts.people = people
            def check(login, text):
                """The model check, on the Provider of the person it happened to, else on an Admin's own."""
                for person in ([login] if login else [p for p in people.logins() if people.is_admin(p)]):
                    if service.providers.names(person):
                        return failures.model_check(service.providers.build(person, service.providers.names(person)[0]["name"]), text)
            if "openrouter.ai" in (env.get("CLOUD_AGENT_BASE_URL") or "") and env.get("CLOUD_AGENT_API_KEY"):
                check = failures.jev_check(env["CLOUD_AGENT_API_KEY"], env["CLOUD_AGENT_BASE_URL"])  # one typed question, no key per person
            service.failures = failures.FailureLog(args.db, insights.current(), check)
            if service.exporter:
                service.exporter.failures = service.failures
            alerts.failures = service.failures
            insights.failed = service.failures.record
            threading.Thread(target=service.wait, daemon=True).start()  # Tasks the last Host left unfinished
            server = web.make_server(service, "127.0.0.1", args.web, public_url=public_url, github=sign_in,
                                     sessions=auth.Sessions(f"{args.db}.sessions"), dev_login=args.dev_login,
                                     people=people, tokens=tokens)
            print(f"Serving on http://127.0.0.1:{args.web} (Ctrl-C to stop)", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            return 0
        done = service.wait()
        if args.resume:
            service.resume(args.resume)
            done.append(args.resume)
        for task_id, allow in ((args.approve, True), (args.reject, False)):
            if task_id:
                service.approve(task_id, allow, wait=True)
                done.append(task_id)
        if args.follow_up:
            service.follow_up(*args.follow_up)
            done.append(args.follow_up[0])
    except (KeyError, RuntimeError, ValueError) as error:
        parser.error(str(error))
    if args.repo:
        done.append(service.submit(args.repo, args.request))
    for task_id in done:
        for event in service.events(task_id):
            if event["type"] == "checkpoint":  # the whole patch every time: only its size is of use here
                event = {"type": "checkpoint", "patch_size": len(event["patch"])}
            print(json.dumps(event))
    for pull_request in github.recording.pull_requests:
        print(pull_request["patch"])
    for task_id in done:
        task = service.task(task_id)
        print(f"Task {task_id} {task['status']}: {task['pull_request'] or task['reason']}")
    return 1 if any(service.task(t)["status"] in ("failed", "paused") for t in done) else 0


class _GitHubs:
    """A local directory is only recorded; anything else is a repository on GitHub, reached with a person's token."""

    def __init__(self, copies, tokens):
        self.recording, self.real, self.login = RecordingGitHub(), GitHub(tokens, copies=copies), None

    def as_(self, login):
        view = copy.copy(self)
        view.login = login
        return view

    def of(self, repo):
        if os.path.isdir(repo):
            return self.recording
        return self.real.as_(self.login)

    def checkout(self, repo, branch=None, **named):
        return self.of(repo).checkout(repo, branch, **named)

    def open_pull_request(self, repo, *args, **named):
        return self.of(repo).open_pull_request(repo, *args, **named)

    def push(self, repo, *args, **named):
        return self.of(repo).push(repo, *args, **named)

    def copy(self, repo, branch=None):
        return self.of(repo).copy(repo, branch)

    def head(self, repo, branch=None):
        return self.of(repo).head(repo, branch)

    def repositories(self, query=""):
        return self.real.as_(self.login).repositories(query)

    def readable(self, repo):
        return self.of(repo).readable(repo)

    def branches(self, repo):
        return self.of(repo).branches(repo)

    def commit_to(self, repo, *args, **named):
        return self.of(repo).commit_to(repo, *args, **named)

    def graph(self, repo, branches):
        return self.of(repo).graph(repo, branches)

    def mark_ready(self, repo, branch):
        return self.of(repo).mark_ready(repo, branch)

    def merge_default(self, repo, branch):
        return self.of(repo).merge_default(repo, branch)

    def pull_request_info(self, repo, branch):
        return self.of(repo).pull_request_info(repo, branch)

    def pull_request_state(self, repo, branch):
        return self.of(repo).pull_request_state(repo, branch)

    def relate(self, repo, url, others, **named):
        return self.of(repo).relate(repo, url, others, **named)

    def unreachable(self, repos):
        return [refused for repo in repos for refused in self.of(repo).unreachable([repo])]


if __name__ == "__main__":
    raise SystemExit(main())
