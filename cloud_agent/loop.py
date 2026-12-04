"""The Agent loop: model calls and tool use, with the Event log as its only memory."""

# shortcut: a fixed step cap, replaced by the 90-minute limit in ticket 07
MAX_STEPS = 100
# how often the agent may claim to be done and be shown wrong
MAX_ATTEMPTS = 5
# shortcut: long output is cut, proper context management is ticket 16
MAX_OUTPUT = 20_000

INSTRUCTIONS = """You carry out one task in a repository.
Before changing any file, find out how its tests are run and call declare_tests (empty command if it has none),
unless the repository sets the command itself in .cloud-agent/test.sh. Never change files under .cloud-agent/.
Never remove existing tests.
If an already failing test belongs to the task, call require_passing for it. Do not fix other failing tests.
To prove your work with temporary tests, use write_check_test: those files are removed before the pull request.
If the repository already has unit tests, also add tests for your change to them. If it has none, add none.
When you are finished, reply without tool calls, describing what you changed and how you verified it."""


class SandboxLost(Exception):
    """The Sandbox itself has died, so there is no point telling the agent and carrying on."""


class Unfinished(Exception):
    """The agent could not bring the work to a state that may become a pull request."""


def _tool(name, description, *params):
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "required": list(params),
                             "properties": {p: {"type": "string"} for p in params}}}


TOOLS = [
    _tool("read_file", "Read a file in the repository.", "path"),
    _tool("write_file", "Create or replace a file in the repository.", "path", "content"),
    _tool("run_command", "Run a shell command in the repository.", "command"),
    _tool("declare_tests", "Name the command that runs the tests; it is run now as the baseline.", "command"),
    _tool("require_passing", "Name an already failing test that this task must make pass.", "test"),
    _tool("write_check_test", "Create a temporary test file and the command that runs it.",
          "path", "content", "command"),
]


def run(task_id, log, provider, sandbox, testing):
    """Work on the Task until the model is done and the testing rules agree; return its last message."""
    attempts = 0
    for _ in range(MAX_STEPS):
        reply = provider.complete(_messages(log.read(task_id)), TOOLS)
        log.append(task_id, "reply", text=reply["text"], tool_calls=reply["tool_calls"])
        if not reply["tool_calls"]:
            problem = testing.verify(reply["text"])
            if problem is None:
                return reply["text"]
            attempts += 1
            if attempts == MAX_ATTEMPTS:
                raise Unfinished(f"still not passing after {MAX_ATTEMPTS} attempts: {problem}")
            log.append(task_id, "feedback", text=problem)
        for call in reply["tool_calls"]:
            log.append(task_id, "tool_started", id=call["id"])
            log.append(task_id, "tool_result", id=call["id"], output=_cut(_use(sandbox, testing, call)))
    raise Unfinished(f"the agent did not finish within {MAX_STEPS} steps")


def _cut(output):
    # the agent must know, or it may rewrite a file from only its beginning
    if len(output) <= MAX_OUTPUT:
        return output
    return f"{output[:MAX_OUTPUT]}\n[cut: {len(output) - MAX_OUTPUT} more characters not shown]"


def _use(sandbox, testing, call):
    try:
        name, args = call["name"], call["input"]
        if name == "read_file":
            return sandbox.read_file(args["path"])
        if name == "run_command":
            code, output = sandbox.run(args["command"])
            return f"exit code {code}\n{output}"
        if name in ("write_file", "declare_tests", "require_passing", "write_check_test"):
            return getattr(testing, name)(**args)
        return f"error: unknown tool {name}"
    except SandboxLost:
        raise
    except Exception as error:  # the model gets to see the failure and try something else
        return f"error: {type(error).__name__}: {error}"


def _messages(events):
    messages = [{"role": "system", "text": INSTRUCTIONS}]
    for event in events:
        if event["type"] == "submitted":
            messages.append({"role": "user", "text": event["request"]})
        elif event["type"] == "feedback":
            messages.append({"role": "user", "text": f"Not done yet. {event['text']}"})
        elif event["type"] == "reply":
            messages.append({"role": "assistant", "text": event["text"], "tool_calls": event["tool_calls"]})
        elif event["type"] == "tool_result":
            messages.append({"role": "tool", "id": event["id"], "output": event["output"]})
    return messages
