"""A real Provider speaking the OpenAI chat format (OpenRouter, OpenAI, Ollama and others)."""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

TIMEOUT = 300
# shortcut: a few fixed retries for rate limits and server faults, resuming a paused Task is ticket 06
RETRIES = 4
RETRY_STATUS = {429, 500, 502, 503, 504}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # following one would hand the key to whatever address the redirect names
    def redirect_request(self, *args):
        return None


class OpenAIProvider:
    def __init__(self, api_key, model, base_url, sleep=time.sleep):
        url = urllib.parse.urlsplit(base_url)
        if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("the base URL must use https, except for a server on this machine")
        self.api_key, self.model, self.sleep = api_key, model, sleep
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.opener = urllib.request.build_opener(_NoRedirect)

    def complete(self, messages, tools):
        answer = self._post({
            "model": self.model,
            "messages": [_to_openai(m) for m in messages],
            "tools": [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
                for t in tools],
        })
        if not answer.get("choices"):
            raise RuntimeError(self._redact(f"the Provider returned no answer: {json.dumps(answer)[:500]}"))
        message = answer["choices"][0]["message"]
        return {"text": message.get("content") or "",
                "tool_calls": [_from_openai(call, i) for i, call in enumerate(message.get("tool_calls") or [])]}

    def _post(self, body):
        request = urllib.request.Request(self.url, json.dumps(body).encode(), {
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"})
        for attempt in range(RETRIES):
            try:
                with self.opener.open(request, timeout=TIMEOUT) as response:
                    return json.load(response)
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")[:500]
                if error.code not in RETRY_STATUS or attempt == RETRIES - 1:
                    raise RuntimeError(self._redact(f"the Provider answered {error.code}: {detail}")) from None
                self.sleep(_wait(error.headers.get("Retry-After"), attempt))

    def _redact(self, text):
        return text.replace(self.api_key, "[key]") if self.api_key else text


def _wait(retry_after, attempt):
    try:
        return min(float(retry_after), 60)
    except (TypeError, ValueError):
        return 5 * 2 ** attempt


def _to_openai(message):
    if message["role"] == "tool":
        return {"role": "tool", "tool_call_id": message["id"], "content": message["output"]}
    result = {"role": message["role"], "content": message["text"]}
    if message.get("tool_calls"):
        result["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
            "name": c["name"], "arguments": json.dumps(c["input"])}} for c in message["tool_calls"]]
    return result


def _from_openai(call, index):
    raw = call["function"].get("arguments") or "{}"
    try:
        arguments = json.loads(raw)
    except ValueError:
        arguments = None
    if not isinstance(arguments, dict):
        arguments = {"unreadable_arguments": raw}  # the tool then fails and the model is told
    return {"id": call.get("id") or f"call-{time.time_ns()}-{index}",
            "name": call["function"]["name"], "input": arguments}


def read_env(path):
    """Settings from a .env file; real environment variables win. Nothing is exported."""
    settings = {}
    if os.path.exists(path):
        with open(path) as file:
            for line in file:
                name, found, value = line.strip().removeprefix("export ").partition("=")
                if found and not name.startswith("#"):
                    settings[name.strip()] = value.strip().strip("\"'")
    return {**settings, **os.environ}
