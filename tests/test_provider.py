"""The real Provider, driven through the Task service against a stand-in server on this machine."""
import contextlib
import io
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from cloud_agent.__main__ import main
from cloud_agent.fakes import LocalSandbox
from cloud_agent.loop import NeedsPerson
from cloud_agent.provider import AnthropicProvider, OpenAIProvider, _wait, read_env
from cloud_agent.service import TaskService

from . import test_task_service as base

KEY = "test-key-123"


def reply(content=None, **calls):
    tool_calls = [{"id": name, "type": "function", "function": {"name": name, "arguments": arguments}}
                  for name, arguments in calls.items()]
    return 200, {"choices": [{"message": {"content": content, "tool_calls": tool_calls}}]}


class ProviderTest(unittest.TestCase):
    setUp_repo = base.TaskServiceTest.setUp

    def setUp(self):
        self.setUp_repo()
        self.requests, self.responses = [], []
        test = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.requests.append((self.path, self.headers["Authorization"] or self.headers["x-api-key"], body))
                # the last answer stands for every later request, retries and resumed attempts included
                status, answer = test.responses.pop(0) if len(test.responses) > 1 else test.responses[0]
                if status == 0:  # drop the connection without answering
                    self.close_connection = True
                    return
                self.send_response(status)
                if status in (301, 302, 307):
                    self.send_header("Location", answer)
                    answer = {}
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/v1"

    def run_task(self, *responses):
        self.responses = list(responses)
        provider = OpenAIProvider(KEY, "some/model:free", self.url, sleep=lambda seconds: None)
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Greet the world")
        return service, task_id, service.task(task_id)

    def test_the_tokens_each_format_reports_are_recorded(self):
        openai = reply("ok")[1] | {"usage": {"prompt_tokens": 70, "completion_tokens": 5}}
        anthropic = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "ok"}], "usage": {
            "input_tokens": 3, "cache_creation_input_tokens": 7, "cache_read_input_tokens": 60, "output_tokens": 5}}
        for make, answer in ((OpenAIProvider, openai), (AnthropicProvider, anthropic)):
            self.responses = [(200, answer)]
            got = make(KEY, "m", self.url).complete([{"role": "user", "text": "hi"}], [])
            cached = {"cached": 60} if make is AnthropicProvider else {}
            self.assertEqual(got["usage"], {"input": 70, "output": 5, **cached}, make)
        self.responses = [(200, openai | {"usage": {"prompt_tokens": 70, "completion_tokens": 5,
                                                   "prompt_tokens_details": {"cached_tokens": 64}}})]
        got = OpenAIProvider(KEY, "m", self.url).complete([{"role": "user", "text": "hi"}], [])
        self.assertEqual(got["usage"], {"input": 70, "output": 5, "cached": 64})
        self.responses = [reply("ok")]  # a server that reports nothing, or nonsense, is not an error
        self.assertNotIn("usage", OpenAIProvider(KEY, "m", self.url).complete([{"role": "user", "text": "hi"}], []))
        self.responses = [(200, reply("ok")[1] | {"usage": {"prompt_tokens": "many"}})]
        self.assertNotIn("usage", OpenAIProvider(KEY, "m", self.url).complete([{"role": "user", "text": "hi"}], []))

    def test_the_anthropic_format_marks_what_to_cache_and_keeps_its_start_unchanged(self):
        def answer(*calls, text=""):
            return 200, {"stop_reason": "tool_use" if calls else "end_turn", "content": [
                {"type": "text", "text": text or "ok"},
                *({"type": "tool_use", "id": f"c{i}{name}", "name": name, "input": given}
                  for i, (name, given) in enumerate(calls))],
                "usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 2}}

        self.responses = [answer(("declare_tests", {"command": ""})),
                          answer(("run_command", {"command": "echo one"}), ("run_command", {"command": "echo two"})),
                          answer(text="Looked.")]
        service = TaskService(self.tmp / "events.db", AnthropicProvider(KEY, "claude-sonnet-5-5", self.url),
                              LocalSandbox, self.github)
        task_id = service.submit(str(self.repo), "Look around")
        self.assertEqual(service.task(task_id)["tokens"]["cached"], 300)
        bodies = [body for _, _, body in self.requests]
        self.assertEqual(len(bodies), 3)

        def marks(value):
            if isinstance(value, dict):
                return ("cache_control" in value) + sum(map(marks, value.values()))
            return sum(map(marks, value)) if isinstance(value, list) else 0

        def blocks(body):
            return [(turn["role"], {k: v for k, v in block.items() if k != "cache_control"})
                    for turn in body["messages"] for block in turn["content"]]

        for body in bodies:  # one mark after the tools and instructions, one at the end of the history
            self.assertEqual(marks(body), 2, body)
            self.assertEqual(body["system"][-1]["cache_control"], {"type": "ephemeral"})
            self.assertEqual(body["messages"][-1]["content"][-1]["cache_control"], {"type": "ephemeral"})
        for earlier, later in zip(bodies, bodies[1:]):  # what was sent before is sent again, byte for byte
            self.assertEqual((earlier["tools"], earlier["system"]), (later["tools"], later["system"]))
            self.assertEqual(blocks(later)[:len(blocks(earlier))], blocks(earlier))

    def test_a_known_model_has_its_context_window_and_others_the_default(self):
        for model, window in (("claude-sonnet-5-5", 1_000_000), ("claude-haiku-4-5", 200_000),
                              ("anthropic/claude-opus-5-5", 1_000_000), ("llama3", 128_000)):
            self.assertEqual(OpenAIProvider(KEY, model, self.url).window, window, model)

    def test_a_task_runs_against_an_openai_compatible_server(self):
        _, _, task = self.run_task(
            reply(declare_tests='{"command": ""}'),
            reply(write_file='{"path": "greeting.txt", "content": "hello world\\n"}'),
            reply("Greeted the world."))
        self.assertEqual(task["status"], "pull_request_opened", task)
        path, authorization, first = self.requests[0]
        self.assertEqual((path, authorization), ("/v1/chat/completions", f"Bearer {KEY}"))
        self.assertEqual(first["model"], "some/model:free")
        self.assertEqual([m["role"] for m in first["messages"]], ["system", "user"])
        self.assertIn("write_file", [t["function"]["name"] for t in first["tools"]])
        asked, answered = self.requests[2][2]["messages"][-2:]
        self.assertEqual(json.loads(asked["tool_calls"][0]["function"]["arguments"])["path"], "greeting.txt")
        self.assertEqual(answered, {"role": "tool", "tool_call_id": "write_file", "content": "written"})

    def test_unreadable_arguments_are_reported_to_the_model(self):
        service, task_id, _ = self.run_task(reply(read_file="{not json"), reply("gave up"))
        [result] = [e for e in service.events(task_id) if e["type"] == "tool_result"]
        self.assertTrue(result["output"].startswith("error:"), result)

    def test_rate_limits_are_retried(self):
        _, _, task = self.run_task((429, {}), (503, {}), reply("nothing to do"))
        self.assertEqual(task["status"], "no_changes", task)

    def test_a_refused_key_pauses_the_task_at_once_without_recording_the_key(self):
        service, task_id, task = self.run_task((401, {"error": {"message": f"bad key {KEY}"}}))
        self.assertEqual(task["status"], "paused")
        self.assertIn("401", task["reason"])
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn(KEY, json.dumps(service.events(task_id)))

    def test_a_providers_error_reaches_the_conversation_without_what_is_private(self):
        private = "ada@example.test, key sk-proj-****wxyz, org-Ab3dEf6hIj9kLm2nOp5q"
        model = "acme/some-model-20250101"
        for status, raised in ((400, RuntimeError), (401, NeedsPerson)):
            for told in (f"{model} does not exist for {private}", f"{model} does not exist" + " " * 1000 + "x " * 60 + private):
                self.responses[:] = [(status, {"error": {"message": told}})]
                with self.assertRaises(raised) as caught:
                    OpenAIProvider(KEY, model, self.url).complete([{"role": "user", "text": "hi"}], [])
                shown = str(caught.exception)
                self.assertIn(f"the Provider answered {status}", shown)
                self.assertIn(f"{model} does not exist", shown)
                for part in ("ada", "sk-proj", "wxyz", "Ab3dEf"):
                    self.assertNotIn(part, shown)

    def test_an_empty_balance_pauses_the_task_at_once(self):
        for status, answer in ((402, {"error": "Insufficient credits"}),
                               (429, {"error": {"message": "x" * 600, "code": "insufficient_quota"}})):
            with self.subTest(status):
                self.requests.clear()
                _, _, task = self.run_task((status, answer))
                self.assertEqual((task["status"], len(self.requests)), ("paused", 1), task)

    def test_an_error_inside_a_successful_response_fails_the_task(self):
        _, _, task = self.run_task((200, {"error": {"message": "model overloaded"}}))
        self.assertIn("model overloaded", task["reason"])

    def test_the_key_is_not_forwarded_to_a_redirect(self):
        _, _, task = self.run_task((307, "http://127.0.0.1:9/elsewhere"))
        self.assertIn("307", task["reason"])

    def test_a_cut_off_answer_is_not_taken_as_done(self):
        cut = (200, {"choices": [{"finish_reason": "length", "message": {"content": "I will now"}}]})
        _, _, task = self.run_task(reply(declare_tests='{"command": ""}'),
                                   reply(write_file='{"path": "a.txt", "content": "a"}'), cut)
        self.assertEqual(task["status"], "paused", task)
        self.assertIn("length", task["reason"])
        self.assertEqual(self.github.pull_requests, [])

    def test_a_key_cut_by_shortening_an_error_does_not_leak(self):
        service, task_id, _ = self.run_task((401, {"error": "x" * 480 + KEY}))
        self.assertNotIn(KEY[:6], json.dumps(service.events(task_id)))

    def test_a_key_with_stray_whitespace_is_trimmed_and_a_broken_one_refused_without_echo(self):
        self.assertEqual(OpenAIProvider(f" {KEY}\n", "m", self.url).api_key, KEY)
        with self.assertRaises(ValueError) as caught:
            OpenAIProvider("abc\ndef", "m", self.url)
        self.assertNotIn("abc", str(caught.exception))

    def test_a_local_server_is_not_reached_through_a_proxy(self):
        with mock.patch.dict("os.environ", {"http_proxy": "http://127.0.0.1:9", "no_proxy": ""}):
            _, _, task = self.run_task(reply("nothing to do"))
        self.assertEqual(task["status"], "no_changes", task)

    def test_network_faults_are_retried(self):
        _, _, task = self.run_task((0, None), (529, {}), (408, {}), reply("nothing to do"))
        self.assertEqual(task["status"], "no_changes", task)

    def test_a_server_that_keeps_sending_bytes_cannot_hold_a_call_forever(self):
        import socket
        import time
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        self.addCleanup(listener.close)

        def trickle():
            while True:
                try:
                    conn, _ = listener.accept()
                except OSError:
                    return
                with conn:
                    conn.recv(65536)
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                    while True:
                        try:
                            conn.sendall(b" ")
                        except OSError:
                            break
                        time.sleep(0.05)
        threading.Thread(target=trickle, daemon=True).start()
        provider = OpenAIProvider(KEY, "some/model:free", f"http://127.0.0.1:{listener.getsockname()[1]}/v1",
                                  sleep=lambda seconds: None)
        with mock.patch("cloud_agent.provider.TIMEOUT", 0.3), mock.patch("cloud_agent.provider.RETRIES", 1):
            started = time.monotonic()
            with self.assertRaises(RuntimeError):
                provider.complete([{"role": "user", "content": "hi"}], [])
        self.assertLess(time.monotonic() - started, 5)

    def test_a_task_runs_against_an_anthropic_server(self):
        answers = [(200, {"stop_reason": "tool_use", "content": [
                       {"type": "text", "text": "Checking."},
                       {"type": "tool_use", "id": "t1", "name": "declare_tests", "input": {"command": ""}}]}),
                   (200, {"stop_reason": "end_turn", "content": [{"type": "text", "text": "nothing to do"}]})]
        self.responses = answers
        provider = AnthropicProvider(KEY, "claude-x", self.url.removesuffix("/v1"), sleep=lambda seconds: None)
        service = TaskService(self.tmp / "events.db", provider, LocalSandbox, self.github)
        task = service.task(service.submit(str(self.repo), "Greet the world"))
        self.assertEqual(task["status"], "no_changes", task)
        (path, key, first), (_, _, second) = self.requests
        self.assertEqual((path, key), ("/v1/messages", KEY))
        self.assertEqual(first["model"], "claude-x")
        self.assertIn("system", first)
        self.assertEqual([m["role"] for m in first["messages"]], ["user"])
        self.assertEqual(first["tools"][0]["input_schema"]["type"], "object")
        self.assertEqual([m["role"] for m in second["messages"]], ["user", "assistant", "user"])
        self.assertEqual(second["messages"][1]["content"][1]["type"], "tool_use")
        self.assertEqual(second["messages"][2]["content"][0]["tool_use_id"], "t1")

    def test_an_anthropic_answer_cut_off_is_not_taken_as_done(self):
        self.responses = [(200, {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "I will"}]})]
        provider = AnthropicProvider(KEY, "claude-x", self.url.removesuffix("/v1"), sleep=lambda seconds: None)
        with self.assertRaises(RuntimeError):
            provider.complete([{"role": "system", "text": "s"}, {"role": "user", "text": "hi"}], [])

    def test_unusual_answers(self):
        _, _, task = self.run_task(
            (200, {"choices": [{"message": {"content": None, "tool_calls": [
                {"id": 7, "function": {"name": "declare_tests", "arguments": {"command": ""}}}]}}]}),
            reply([{"type": "text", "text": "nothing "}, {"type": "text", "text": "to do"}]))
        self.assertEqual((task["status"], task["reason"]), ("no_changes", "nothing to do"))
        for broken in ([], {"choices": [{}]}, {"choices": [{"message": {"tool_calls": [{}]}}]}):
            with self.subTest(broken):
                _, _, task = self.run_task((200, broken))
                self.assertIn("could not be read", task["reason"])

    def test_odd_retry_delays_are_survived(self):
        waits = []
        self.responses = [(429, {}), reply("ok")]
        provider = OpenAIProvider(KEY, "m", self.url, sleep=waits.append)
        for header in ("-1", "nan", "9999"):
            self.assertTrue(0 <= _wait(header, 0) <= 60, header)
        provider.complete([], [])

    def test_env_file_tolerates_a_bom_comments_and_empty_variables(self):
        env = self.tmp / ".env"
        env.write_bytes(b'\xef\xbb\xbfCLOUD_AGENT_API_KEY=abc # mine\nCLOUD_AGENT_MODEL="a#b"\n')
        with mock.patch.dict("os.environ", {"CLOUD_AGENT_API_KEY": ""}):
            settings = read_env(env)
        self.assertEqual((settings["CLOUD_AGENT_API_KEY"], settings["CLOUD_AGENT_MODEL"]), ("abc", "a#b"))

    def test_a_bad_base_url_is_explained_without_a_traceback(self):
        env = self.tmp / ".env"
        env.write_text("CLOUD_AGENT_API_KEY=k\nCLOUD_AGENT_MODEL=m\nCLOUD_AGENT_BASE_URL=http://example.test\n")
        argv = ["cloud_agent", str(self.repo), "x", "--env-file", str(env)]
        with mock.patch.dict("os.environ", {}, clear=False), mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit):
                main()
        self.assertIn("https", errors.getvalue())

    def test_the_key_is_not_sent_unencrypted_across_a_network(self):
        with self.assertRaises(ValueError):
            OpenAIProvider(KEY, "m", "http://example.test/v1")

    def test_env_file_is_read_and_the_environment_wins(self):
        env = self.tmp / ".env"
        env.write_text('# comment\nCLOUD_AGENT_MODEL=from-file\nexport CLOUD_AGENT_API_KEY="quoted"\n')
        with mock.patch.dict("os.environ", {"CLOUD_AGENT_MODEL": "from-environment"}):
            settings = read_env(env)
        self.assertEqual((settings["CLOUD_AGENT_MODEL"], settings["CLOUD_AGENT_API_KEY"]),
                         ("from-environment", "quoted"))

    def test_a_real_model_is_never_run_without_isolation(self):
        argv = ["cloud_agent", str(self.repo), "x", "--sandbox", "local"]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(io.StringIO()) as errors:
            with self.assertRaises(SystemExit):
                main()
        self.assertIn("isolation", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
