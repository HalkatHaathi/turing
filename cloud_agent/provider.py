"""A real Provider speaking the OpenAI chat format (OpenRouter, OpenAI, Ollama and others)."""
import http.client
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import insights
from .failures import scrub
from .loop import COMPACT_AT, WINDOW, NeedsPerson

TIMEOUT = 300
# quick retries for passing faults; longer ones are for the Task service to resume
RETRIES = 4
# how much of an answer an error is made from; `_clean` cuts it far shorter, after taking out what is private
LONGEST = 2000
# answers that stopped for these reasons are incomplete, however finished they read
INCOMPLETE = ("length", "content_filter", "error")
LOCAL = ("localhost", "127.0.0.1", "::1")
# context windows in tokens of models we know; others get loop.WINDOW until a person says otherwise
WINDOWS = {**dict.fromkeys((
    "claude-fable-5-2", "claude-fable-5-1", "claude-fable-5", "claude-opus-5-5", "claude-opus-5", "claude-opus-4-8",
    "claude-opus-4-7", "claude-opus-4-6", "claude-sonnet-5-5", "claude-sonnet-5", "claude-sonnet-4-6",
    "claude-haiku-5-5"), 1_000_000), "claude-haiku-4-5": 200_000}


def window_of(model):
    return WINDOWS.get(model.rsplit("/", 1)[-1], WINDOW)  # routers put the maker before a slash


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # following one would hand the key to whatever address the redirect names
    def redirect_request(self, *args):
        return None


class OpenAIProvider:
    images = False  # tool results are text only here: a browser's page is read, not seen
    def __init__(self, api_key, model, base_url, sleep=time.sleep):
        url = urllib.parse.urlsplit(base_url)
        local = url.hostname in LOCAL
        if url.scheme != "https" and not local:
            raise ValueError("the base URL must use https, except for a server on this machine")
        api_key = api_key.strip()
        if not all("!" <= char <= "~" for char in api_key):
            raise ValueError("the API key contains spaces or unprintable characters")
        self.api_key, self.model, self.sleep = api_key, model, sleep
        self.window, self.compact_at = window_of(model), COMPACT_AT
        self.url = base_url.rstrip("/") + "/chat/completions"
        # a proxy would receive the key in the clear on its way to a local server
        self.opener = urllib.request.build_opener(
            _NoRedirect, *([urllib.request.ProxyHandler({})] if local else []))

    def complete(self, messages, tools):
        try:
            return self._complete(messages, tools)
        except NeedsPerson as error:
            raise NeedsPerson(self._clean(str(error))) from None
        except Exception as error:  # the one way out: everyone who can open the Task reads these
            raise RuntimeError(self._clean(str(error) if isinstance(error, RuntimeError)
                                           else f"{type(error).__name__}: {error}")) from None

    def _complete(self, messages, tools):
        body = {"model": self.model, "messages": [_to_openai(m) for m in messages]}
        if tools:  # some servers refuse an empty list
            body["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
                for t in tools]
        answer = self._post(body)
        try:
            choice = answer["choices"][0]
            if choice.get("finish_reason") in INCOMPLETE:
                raise RuntimeError(f"the Provider's answer is incomplete: {choice['finish_reason']}")
            message = choice["message"]
            return {"text": _text(message.get("content")),
                    "tool_calls": [_from_openai(c, i) for i, c in enumerate(message.get("tool_calls") or [])],
                    **_usage(answer, ("prompt_tokens",), "completion_tokens",
                             lambda usage: (usage.get("prompt_tokens_details") or {}).get("cached_tokens"))}
        except (AttributeError, IndexError, KeyError, TypeError):
            shown = self._redact(json.dumps(answer))[:LONGEST]
            raise RuntimeError(f"the Provider's answer could not be read: {shown}") from None

    def _post(self, body):
        request = urllib.request.Request(self.url, json.dumps(body).encode(), {
            **self.headers(), "Content-Type": "application/json"})
        for attempt in range(RETRIES):
            retry_after = None
            try:
                with insights.timed("provider", "complete", urllib.parse.urlsplit(self.url).hostname):
                    return self._once(request)
            except urllib.error.HTTPError as error:
                # redact before shortening, or a key lying across the cut survives in part
                with error:
                    answered = self._redact(error.read().decode(errors="replace"))
                problem = f"the Provider answered {error.code}: {answered[:LONGEST]}"
                # a bad key or an empty balance: asking again cannot help
                if error.code in (401, 402, 403) or "insufficient_quota" in answered:
                    raise NeedsPerson(problem) from None
                if not (error.code in (408, 429) or error.code >= 500):
                    raise RuntimeError(problem) from None
                retry_after = error.headers.get("Retry-After")
            except (OSError, http.client.HTTPException, ValueError) as error:
                problem = f"the Provider could not be reached or read: {type(error).__name__}: {error}"
            if attempt < RETRIES - 1:
                self.sleep(_wait(retry_after, attempt))
        raise RuntimeError(problem)

    def _once(self, request):
        # TIMEOUT restarts on every byte, so a server trickling bytes could hold a call forever;
        # shortcut: the abandoned call's thread lingers until its socket gives up
        done = {}

        def call():
            try:
                with self.opener.open(request, timeout=TIMEOUT) as response:
                    done["answer"] = json.load(response)
            except BaseException as error:
                done["error"] = error
        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        thread.join(TIMEOUT * 2)
        if "error" in done:
            raise done["error"]
        if "answer" not in done:
            # not an OSError, so that it is not retried: another try would run beside this one, still reading
            raise RuntimeError(f"the Provider gave no complete answer within {TIMEOUT * 2} seconds")
        return done["answer"]

    def headers(self):
        return {"Authorization": f"Bearer {self.api_key}"}

    def _redact(self, text):
        return text.replace(self.api_key, "[key]") if self.api_key else text

    def _clean(self, text):
        """An error fit for the conversation. The model's name stays: it says what to fix, yet looks like a repository."""
        named = rf"(?<![\w/.-]){re.escape(self.model)}(?![\w/-])"
        return scrub(re.sub(named, "\0", self._redact(text))).replace("\0", self.model)


class AnthropicProvider(OpenAIProvider):
    """The same Provider speaking the Anthropic Messages format (the base URL is the server's root)."""

    images = True  # a tool's screenshot goes back to the model as a picture

    def __init__(self, api_key, model, base_url, sleep=time.sleep):
        super().__init__(api_key, model, base_url, sleep)
        self.url = base_url.rstrip("/") + "/v1/messages"

    def headers(self):
        return {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}

    def _complete(self, messages, tools):
        system, turns = "", []
        for message in messages:
            if message["role"] == "system":
                system += message["text"] + "\n"
                continue
            if message["role"] == "assistant":
                blocks = [{"type": "text", "text": message["text"]}] if message["text"].strip() else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["input"]}
                           for c in message.get("tool_calls") or []]
                turns.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(nothing)"}]})
                continue
            if message["role"] == "tool":
                text = message["output"] or "(no output)"
                block = {"type": "tool_result", "tool_use_id": message["id"],
                         "content": [{"type": "text", "text": text}, {"type": "image", "source": {
                             "type": "base64", "media_type": "image/jpeg", "data": message["image"]}}]
                         if message.get("image") else text}
            else:
                block = {"type": "text", "text": message["text"] or "(nothing)"}
            if turns and turns[-1]["role"] == "user":  # results and the next words travel in one turn
                content = turns[-1]["content"]
                content.insert(sum(b["type"] == "tool_result" for b in content), block) \
                    if block["type"] == "tool_result" else content.append(block)
            else:
                turns.append({"role": "user", "content": [block]})
        # Cache marks: one closes the tools and instructions, which stay the same for the whole Task; one ends
        # the history, so that the next request reads all of it from the cache instead of paying for it again
        if turns:
            turns[-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}] if system else system
        body = {"model": self.model, "max_tokens": 8192, "system": system, "messages": turns}
        if tools:
            body["tools"] = [{"name": t["name"], "description": t["description"],
                              "input_schema": t["input_schema"]} for t in tools]
        answer = self._post(body)
        try:
            if answer["stop_reason"] not in ("end_turn", "tool_use", "stop_sequence"):
                raise RuntimeError(f"the Provider's answer is incomplete: {answer['stop_reason']}")
            blocks = answer["content"]
            return {"text": "".join(b["text"] for b in blocks if b["type"] == "text"),
                    "tool_calls": [{"id": b["id"], "name": b["name"], "input": b["input"]}
                                   for b in blocks if b["type"] == "tool_use"],
                    # cached tokens are reported apart, yet fill the context all the same
                    **_usage(answer, ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"),
                             "output_tokens", lambda usage: usage.get("cache_read_input_tokens"))}
        except (AttributeError, KeyError, TypeError):
            shown = self._redact(json.dumps(answer))[:LONGEST]
            raise RuntimeError(f"the Provider's answer could not be read: {shown}") from None


def _usage(answer, inputs, output, cached):
    """{"usage": ...} as the server counted it, or nothing: a missing or odd count is not worth failing over."""
    try:
        usage = answer["usage"]
        counted = {"input": sum(int(usage.get(name) or 0) for name in inputs), "output": int(usage.get(output) or 0)}
        if read := int(cached(usage) or 0):  # part of the input, not on top of it
            counted["cached"] = read
    except (AttributeError, KeyError, TypeError, ValueError):
        return {}
    return {"usage": counted} if counted["input"] > 0 else {}


def _wait(retry_after, attempt):
    try:
        seconds = float(retry_after)
    except (TypeError, ValueError):
        seconds = -1
    return min(seconds, 60) if seconds >= 0 else 5 * 2 ** attempt


def _text(content):
    if isinstance(content, list):  # some servers answer in parts
        return "".join(part.get("text", "") for part in content)
    return content or ""


def _to_openai(message):
    if message["role"] == "tool":
        return {"role": "tool", "tool_call_id": message["id"], "content": message["output"]}
    result = {"role": message["role"], "content": message["text"]}
    if message.get("tool_calls"):
        result["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
            "name": c["name"], "arguments": json.dumps(c["input"])}, **({"extra_content": c["extra"]} if c.get("extra") else {})}
            for c in message["tool_calls"]]
    return result


def _from_openai(call, index):
    raw = call["function"].get("arguments") or "{}"
    try:
        arguments = raw if isinstance(raw, dict) else json.loads(raw)
    except (TypeError, ValueError):
        arguments = None
    if not isinstance(arguments, dict):
        arguments = {"unreadable_arguments": raw}  # the tool then fails and the model is told
    # Gemini's thought signature: it refuses the next request unless each call is sent back with it
    return {"id": str(call.get("id") or f"call-{time.time_ns()}-{index}"),
            "name": call["function"]["name"], "input": arguments,
            **({"extra": call["extra_content"]} if call.get("extra_content") else {})}


def read_env(path):
    """Settings from a .env file; real environment variables win unless empty. Nothing is exported."""
    settings = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as file:
            for line in file:
                name, found, value = line.strip().removeprefix("export ").partition("=")
                if found and not name.startswith("#"):
                    value = value.strip()
                    if value[:1] in ("'", '"'):
                        value = value[1:].partition(value[0])[0]
                    else:
                        value = value.partition(" #")[0].strip()
                    settings[name.strip()] = value
    return {**settings, **{name: value for name, value in os.environ.items() if value}}
