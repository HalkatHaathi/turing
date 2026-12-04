"""The same Task service, with the real Docker Sandbox. Skipped unless Docker and the image are ready."""
import subprocess
import unittest

from cloud_agent.docker_sandbox import IMAGE, DockerSandbox
from cloud_agent.fakes import ScriptedProvider
from cloud_agent.service import TaskService

from . import test_task_service as base


def image_ready():
    try:
        done = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


@unittest.skipUnless(image_ready(), f"needs a running Docker with {IMAGE}")
class DockerSandboxTest(unittest.TestCase):
    setUp = base.TaskServiceTest.setUp
    commit_setup_script = base.TaskServiceTest.commit_setup_script
    outputs = base.TaskServiceTest.outputs
    run_task = base.TaskServiceTest.run_task

    def service(self, *replies):
        return TaskService(self.tmp / "events.db", ScriptedProvider(replies), DockerSandbox, self.github)

    def test_task_runs_in_a_container_and_opens_a_pull_request(self):
        self.commit_setup_script("echo ready > installed.txt\n")
        service, task_id = self.run_task(
            base.call("run_command", command="uname -s; cat installed.txt; python3 -c 'print(1)'; node -e 0"),
            base.call("write_file", path="notes/crlf.dat", content="a\r\nb\r\n"),
            base.call("read_file", path="notes/crlf.dat"),
            base.call("run_command", command="sleep 60 & echo hi; exit 3"),
            base.say("done"),
        )
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))
        self.assertEqual(self.outputs(service, task_id),
                         ["exit code 0\nLinux\nready\n1\n", "written", "a\r\nb\r\n", "exit code 3\nhi\n"])
        patch = self.github.pull_requests[0]["patch"]
        self.assertIn("notes/crlf.dat", patch)
        self.assertNotIn("installed.txt", patch)

    def test_commands_cannot_see_the_hosts_files(self):
        secret = self.tmp / "host-only.txt"
        secret.write_text("secret")
        service, task_id = self.run_task(base.call("run_command", command=f"cat {secret}"), base.say("done"))
        self.assertTrue(self.outputs(service, task_id)[0].startswith("exit code 1\n"))


if __name__ == "__main__":
    unittest.main()
