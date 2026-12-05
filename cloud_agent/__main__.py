"""Submit a Task. For owner/name on GitHub a real pull request is opened; for a local
git repository the pull request is only recorded."""
import argparse
import json
import os

from .docker_sandbox import DockerSandbox
from .fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from .github import GitHubApp
from .provider import OpenAIProvider, read_env
from .service import TaskService

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def main():
    parser = argparse.ArgumentParser(prog="cloud_agent", description=__doc__)
    parser.add_argument("repo", help="owner/name on GitHub, or the path of a local git repository")
    parser.add_argument("request", help="the Task in plain text")
    parser.add_argument("--script", help="JSON list of replies to use instead of a real model. With the "
                                         "local Sandbox its commands run on THIS machine: read it first.")
    parser.add_argument("--sandbox", choices=["docker", "local"], default="docker")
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
        if missing:
            parser.error(f"set {' and '.join(missing)} in {args.env_file} (see .env.example)")
        try:
            provider = OpenAIProvider(settings["CLOUD_AGENT_API_KEY"], settings["CLOUD_AGENT_MODEL"],
                                      settings.get("CLOUD_AGENT_BASE_URL") or DEFAULT_BASE_URL)
        except ValueError as error:
            parser.error(str(error))

    new_sandbox = DockerSandbox if args.sandbox == "docker" else LocalSandbox
    if os.path.isdir(args.repo):
        github = RecordingGitHub()
    else:
        settings = read_env(args.env_file)
        app_id = settings.get("CLOUD_AGENT_GITHUB_APP_ID")
        key = settings.get("CLOUD_AGENT_GITHUB_PRIVATE_KEY")
        if not (app_id and key):
            parser.error(f"{args.repo} is not a local repository; for GitHub set CLOUD_AGENT_GITHUB_APP_ID "
                         f"and CLOUD_AGENT_GITHUB_PRIVATE_KEY in {args.env_file}")
        # a relative key path is relative to the settings file
        key = os.path.join(os.path.dirname(os.path.abspath(args.env_file)), key)
        try:
            github = GitHubApp(app_id, key)
        except ValueError as error:
            parser.error(str(error))
    service = TaskService(args.db, provider, new_sandbox, github)
    task_id = service.submit(args.repo, args.request)
    for event in service.events(task_id):
        print(json.dumps(event))
    for pull_request in getattr(github, "pull_requests", []):
        print(pull_request["patch"])
    task = service.task(task_id)
    print(f"{task['status']}: {task['pull_request'] or task['reason']}")
    return 1 if task["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
