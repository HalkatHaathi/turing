"""Submit a Task against a local git repository. Pull requests are recorded, not opened."""
import argparse
import json

from .docker_sandbox import DockerSandbox
from .fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from .provider import OpenAIProvider, read_env
from .service import TaskService

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"


def main():
    parser = argparse.ArgumentParser(prog="cloud_agent", description=__doc__)
    parser.add_argument("repo", help="path to a local git repository")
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
    github = RecordingGitHub()
    service = TaskService(args.db, provider, new_sandbox, github)
    task_id = service.submit(args.repo, args.request)
    for event in service.events(task_id):
        print(json.dumps(event))
    for pull_request in github.pull_requests:
        print(pull_request["patch"])
    return 1 if service.task(task_id)["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
