"""Submit a Task. For owner/name on GitHub a real pull request is opened; for a local
git repository the pull request is only recorded. Tasks interrupted earlier are finished first."""
import argparse
import json
import threading
import os
import secrets

from . import qdrant
from .connectors import Registry
from .context import Context, LocalEmbedder
from .docker_sandbox import DockerSandbox
from .fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from .github import GitHubApp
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
    parser.add_argument("--dev-user", metavar="NAME",
                        help="with --web, act as this person when no Tailscale identity is sent: for trying the app "
                             "on this machine only, never together with `tailscale serve`")
    parser.add_argument("--tasks-at-once", type=int, default=3, metavar="N",
                        help="how many Tasks work at once; the others queue (default 3)")
    parser.add_argument("--web", type=int, metavar="PORT",
                        help="serve the web app on this machine only; put it on your tailnet with "
                             "`tailscale serve` (which supplies who is asking)")
    parser.add_argument("--output-days", type=int, default=30, metavar="N",
                        help="remove a Task's saved long outputs N days after its last activity (default 30)")
    parser.add_argument("--output-task-mb", type=int, default=50, metavar="MB",
                        help="most disk one Task's saved outputs may take (default 50)")
    parser.add_argument("--output-host-mb", type=int, default=1000, metavar="MB",
                        help="most disk all saved outputs may take (default 1000)")
    parser.add_argument("--qdrant-url", default="http://127.0.0.1:6333", help="where Qdrant, the vector database for "
                        "Context items, answers (default: on this computer)")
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
    github = _GitHubs(args.env_file)
    context = connectors = None
    if args.web:
        key_file = f"{args.db}.qdrant"  # the key Qdrant answers to; only this account may read it
        if not os.path.exists(key_file):
            with open(os.open(key_file, os.O_WRONLY | os.O_CREAT, 0o600), "w") as file:
                file.write(secrets.token_urlsafe(32))
        key = open(key_file).read().strip()
        if args.start_qdrant:
            qdrant.start(key)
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
                              connectors=connectors)  # the editor needs a kept Sandbox
        if args.web:
            from . import web
            threading.Thread(target=service.wait, daemon=True).start()  # Tasks the last Host left unfinished
            server = web.make_server(service, "127.0.0.1", args.web, dev_user=args.dev_user)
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
    """A local directory is only recorded; anything else is a repository on GitHub."""

    def __init__(self, env_file):
        self.env_file, self.recording, self.app = env_file, RecordingGitHub(), None

    def of(self, repo):
        if os.path.isdir(repo):
            return self.recording
        if self.app is None:
            settings = read_env(self.env_file)
            app_id = settings.get("CLOUD_AGENT_GITHUB_APP_ID")
            key = settings.get("CLOUD_AGENT_GITHUB_PRIVATE_KEY")
            if not (app_id and key):
                raise ValueError(f"{repo} is not a local repository; for GitHub set CLOUD_AGENT_GITHUB_APP_ID "
                                 f"and CLOUD_AGENT_GITHUB_PRIVATE_KEY in {self.env_file}")
            # a relative key path is relative to the settings file
            self.app = GitHubApp(app_id, os.path.join(os.path.dirname(os.path.abspath(self.env_file)), key))
        return self.app

    def checkout(self, repo, branch=None):
        return self.of(repo).checkout(repo, branch)

    def open_pull_request(self, repo, *args, **named):
        return self.of(repo).open_pull_request(repo, *args, **named)

    def push(self, repo, *args, **named):
        return self.of(repo).push(repo, *args, **named)


if __name__ == "__main__":
    raise SystemExit(main())
