"""A Host process for the recovery tests to kill: python -m tests.crash_child DB REPO REPLIES"""
import json
import os
import sys
from pathlib import Path

from cloud_agent.fakes import LocalSandbox, RecordingGitHub, ScriptedProvider
from cloud_agent.service import TaskService


class DyingProvider(ScriptedProvider):
    def complete(self, messages, tools):
        reply = super().complete(messages, tools)
        if reply == "die":
            os._exit(9)
        return reply


if __name__ == "__main__":
    db, repo, replies = sys.argv[1:]
    Path(db + ".pid").write_text(str(os.getpid()))  # for a command that kills this Host
    service = TaskService(db, DyingProvider(json.loads(replies)), LocalSandbox, RecordingGitHub())
    if repo:
        service.submit(repo, "Greet the world")
    service.wait()
