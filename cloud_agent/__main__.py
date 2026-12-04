"""Submit a Task against a local git repository, with a scripted Provider and recorded pull requests."""
import argparse
import json

from .fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from .service import TaskService


def main():
    parser = argparse.ArgumentParser(prog="cloud_agent", description=__doc__)
    parser.add_argument("repo", help="path to a local git repository")
    parser.add_argument("request", help="the Task in plain text")
    parser.add_argument("--script", required=True,
                        help="JSON list of replies. With the local Sandbox its commands run on "
                             "THIS machine: read it first.")
    parser.add_argument("--sandbox", choices=["local", "modal"], default="local")
    parser.add_argument("--db", default="events.db", help="Event log file")
    args = parser.parse_args()

    with open(args.script) as file:
        replies = json.load(file)
    new_sandbox = LocalSandbox
    if args.sandbox == "modal":
        from .modal_sandbox import ModalSandbox  # so local runs need no installed packages
        new_sandbox = ModalSandbox
    github = RecordingGitHub()
    service = TaskService(args.db, ScriptedProvider(replies), new_sandbox, github)
    task_id = service.submit(args.repo, args.request)
    for event in service.events(task_id):
        print(json.dumps(event))
    for pull_request in github.pull_requests:
        print(pull_request["patch"])
    return 1 if service.task(task_id)["status"] == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
