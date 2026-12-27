"""The same Task service, with the real Docker Sandbox. Skipped unless Docker and the image are ready."""
import base64
import functools
import http.client
import http.server
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from cloud_agent import docker_sandbox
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


class ImageTest(unittest.TestCase):
    """Needs no Docker: the commands are answered here."""

    def start_together(self, build_code):
        built, builds, all_asked = threading.Event(), [], threading.Barrier(4)
        first = threading.local()

        def docker(*args, **kwargs):
            if args[0] == "build":
                builds.append(1)
                time.sleep(0.2)
                if not build_code:
                    built.set()
                return subprocess.CompletedProcess(args, build_code, b"", b"no network")
            missing = not built.is_set()
            if not hasattr(first, "asked"):
                first.asked = True
                all_asked.wait(10)  # all four find it missing before anyone builds
            return subprocess.CompletedProcess(args, int(missing), b"", b"")

        def start():
            try:
                docker_sandbox._ensure_image()
            except RuntimeError as error:
                return str(error)

        with mock.patch.object(docker_sandbox, "_docker", docker), ThreadPoolExecutor(4) as pool:
            results = [f.result(20) for f in [pool.submit(start) for _ in range(4)]]
            return len(builds), results

    def test_sandboxes_starting_together_share_one_build(self):
        builds, results = self.start_together(0)
        self.assertEqual((builds, results), (1, [None] * 4))

    def test_a_failed_build_is_shared_too_and_a_later_start_tries_again(self):
        for _ in range(2):  # the second round is the later start: it builds once more
            builds, results = self.start_together(1)
            self.assertEqual(builds, 1)
            self.assertTrue(all("no network" in r for r in results), results)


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

    def test_a_file_differing_only_in_case_is_a_change(self):
        service, task_id = self.run_task(base.call("write_file", path="Greeting.txt", content="x\n"), base.say("done"))
        self.assertEqual(service.task(task_id)["status"], "pull_request_opened", service.task(task_id))

    def test_a_sandbox_left_by_a_killed_host_is_removed_by_the_next_one(self):
        leave = ("import os; from cloud_agent.docker_sandbox import DockerSandbox; "
                 "print(DockerSandbox().__enter__().name, flush=True); os._exit(9)")
        left = subprocess.run([sys.executable, "-c", leave], cwd=Path(__file__).parent.parent,
                              capture_output=True, text=True, timeout=120).stdout.strip()
        listed = lambda: subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}"],
                                        capture_output=True, text=True, timeout=60).stdout.split()
        self.assertIn(left, listed())
        with DockerSandbox() as mine:
            with DockerSandbox():
                self.assertNotIn(left, listed())
                self.assertIn(mine.name, listed())

    def test_a_sandbox_that_keeps_dying_pauses_the_task(self):
        with mock.patch.object(docker_sandbox, "MAX_SECONDS", 3):
            service, task_id = self.run_task(*[base.call("run_command", command="sleep 6")] * 3, base.say("done"))
        task = service.task(task_id)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("Sandbox is gone", task["reason"])
        self.assertLessEqual(len([e for e in service.events(task_id) if e["type"] == "reply"]), 4)

    def test_oversized_output_and_files_that_never_end_are_cut_off(self):
        with mock.patch.object(docker_sandbox, "MAX_BYTES", 1000), \
                mock.patch.object(docker_sandbox, "FILE_TIMEOUT", 2):
            with DockerSandbox() as sandbox:
                code, output = sandbox.run("head -c 5000 /dev/zero | tr '\\0' x", workdir="/tmp")
                self.assertEqual((code, output.count("x") < 1100), (1, True))
                self.assertIn("output over", output)
                sandbox.run("mkfifo /tmp/pipe", workdir="/tmp")
                for path in ("/tmp/pipe", "/dev/zero"):
                    with self.assertRaises(RuntimeError):
                        sandbox.read_file(path)

    def test_python_and_pip_work_as_setup_scripts_expect(self):
        service, task_id = self.run_task(
            base.call("run_command", command="python -c 'print(2)'; echo $PIP_BREAK_SYSTEM_PACKAGES"),
            base.say("done"))
        self.assertEqual(self.outputs(service, task_id), ["exit code 0\n2\n1\n"])

    def test_the_host_and_local_network_are_unreachable_but_the_internet_is_not(self):
        # serves an empty directory: it listens on every interface while the test runs
        empty = self.tmp / "empty"
        empty.mkdir()
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(empty))
        server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_port
        with DockerSandbox() as sandbox, DockerSandbox() as neighbour:
            neighbour.run("nohup python -m http.server 8000 >/dev/null 2>&1 &", workdir="/tmp")
            address = neighbour.run("hostname -i", workdir="/tmp")[1].strip()
            gateway = "$(python -c \"import socket,struct;print([socket.inet_ntoa(struct.pack('<L',int(l.split()[2],16)))" \
                      " for l in open('/proc/net/route') if l.split()[1]=='00000000'][0])\")"
            for target in (f"host.docker.internal:{port}", f"192.168.5.2:{port}", f"{gateway}:{port}",
                           f"{address}:8000", "192.168.1.1", "100.100.100.100"):
                code, output = sandbox.run(f"curl -sS -m 5 http://{target}/", workdir="/tmp")
                self.assertNotEqual(code, 0, f"reached {target}: {output[:200]}")
            # its own servers still work, and so does the internet
            sandbox.run("nohup python -m http.server 8000 >/dev/null 2>&1 &", workdir="/tmp")
            for command in ("sleep 1; curl -sSf -m 5 -o /dev/null http://localhost:8000/",
                            "curl -sSf -m 20 -o /dev/null https://pypi.org/simple/six/"):
                self.assertEqual(sandbox.run(command, workdir="/tmp"), (0, ""), command)

    def test_the_editor_listens_on_the_host_only_and_needs_the_hosts_secret(self):
        with DockerSandbox() as sandbox:
            published = subprocess.run(["docker", "port", sandbox.name], capture_output=True, text=True).stdout
            self.assertTrue(published.strip() and all(line.split(" -> ")[1].startswith("127.0.0.1:")
                                                      for line in published.splitlines()), published)
            port, headers = sandbox.editor()
            def get(path, headers):
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                connection.request("GET", path, headers=headers)
                answer = connection.getresponse()
                return answer.status, answer.getheader("Location") or ""

            status, where = get("/", {})
            self.assertEqual(status, 302)
            self.assertIn("login", where)  # no way in without the secret
            self.assertEqual(get("/?folder=/workspace/repo", headers)[0], 200)
            self.assertNotEqual(sandbox.run("iptables -S OUTPUT", workdir="/tmp")[0], 0)  # still cannot change rules

    def test_the_browser_can_be_driven_and_watched_from_the_host_only(self):
        with DockerSandbox() as sandbox:
            page = "data:text/html,<title>Hi</title><button onclick=\"document.title='Clicked'\" style=\"position:fixed;left:0;top:0;width:300px;height:300px\">go</button>"
            self.assertIn("Hi", sandbox.browser("open", {"url": page})[0])
            sandbox.browser("click", {"x": "50", "y": "50"})
            self.assertIn("Clicked", sandbox.browser("text", {})[0])
            text, image = sandbox.browser("screenshot", {})
            self.assertTrue(base64.b64decode(image).startswith(b"\xff\xd8"))  # a JPEG
            port, headers, query = sandbox.viewer()
            self.assertRegex(query, r"^password=[A-Za-z0-9]{8}$")
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            connection.request("GET", "/vnc.html")
            self.assertEqual(connection.getresponse().status, 200)
            published = subprocess.run(["docker", "port", sandbox.name], capture_output=True, text=True).stdout
            self.assertTrue(all(line.split(" -> ")[1].startswith("127.0.0.1:") for line in published.splitlines()))

    def test_the_agent_cannot_remove_the_block(self):
        with DockerSandbox() as sandbox:
            code, _ = sandbox.run("iptables -F OUTPUT", workdir="/tmp")
            self.assertNotEqual(code, 0)

    def test_commands_cannot_see_the_hosts_files(self):
        secret = self.tmp / "host-only.txt"
        secret.write_text("secret")
        service, task_id = self.run_task(base.call("run_command", command=f"cat {secret}"), base.say("done"))
        self.assertTrue(self.outputs(service, task_id)[0].startswith("exit code 1\n"))


if __name__ == "__main__":
    unittest.main()
