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


RESTORED = ("The work was interrupted and continues in a new Sandbox. Your file changes were restored; "
            "anything installed or running was not, nor were commits or stashes made there "
            "(committed changes are kept as changes; stashed ones are lost).")


class Interrupted(Exception):
    """A passing fault: the work can be taken up again in a new Sandbox."""


class SandboxLost(Interrupted):
    """The Sandbox itself has died, so there is no point telling the agent and carrying on."""


class NeedsPerson(Exception):
    """Trying again cannot help until a person changes something, such as the API key."""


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


def run(task_id, log, provider, sandbox, testing, resumed=False):
    """Work on the Task until the model is done and the testing rules agree; return its last message."""
    reply = _unhandled(log.read(task_id))
    if reply and reply["tool_calls"]:
        _take_up(task_id, log, sandbox, testing, reply)
        reply = None
    if resumed:
        log.append(task_id, "restored")
    while True:
        if reply is None:
            reply = _ask(task_id, log, provider)
        if not reply["tool_calls"]:
            problem = testing.verify(reply["text"])
            if problem is None:
                return reply["text"]
            if _count(log.read(task_id), "feedback") + 1 >= MAX_ATTEMPTS:
                raise Unfinished(f"still not passing after {MAX_ATTEMPTS} attempts: {problem}")
            log.append(task_id, "feedback", text=problem)
        for call in reply["tool_calls"]:
            _step(task_id, log, sandbox, testing, call)
        reply = None


def _ask(task_id, log, provider):
    events = log.read(task_id)
    if _count(events, "reply") >= MAX_STEPS:
        raise Unfinished(f"the agent did not finish within {MAX_STEPS} steps")
    try:
        reply = provider.complete(_messages(events), TOOLS)
    except NeedsPerson:
        raise
    except Exception as error:
        raise Interrupted(f"{type(error).__name__}: {error}") from None
    log.append(task_id, "reply", text=reply["text"], tool_calls=reply["tool_calls"])
    return reply


def _count(events, type):
    return sum(event["type"] == type for event in events)


def _unhandled(events):
    """The last reply, if an earlier attempt stopped before it had been fully acted on."""
    for index in reversed(range(len(events))):
        if events[index]["type"] == "reply":
            reply, after = events[index], events[index + 1:]
            if reply["tool_calls"]:
                done = _count(after, "tool_result") >= len(reply["tool_calls"])
            else:
                done = _count(after, "feedback") > 0
            return None if done else reply
    return None


def _take_up(task_id, log, sandbox, testing, reply):
    """Answer the calls an earlier attempt left open, without blindly running a command twice."""
    events = log.read(task_id)
    since = events[max(i for i, e in enumerate(events) if e["type"] == "reply"):]
    started = {e["id"] for e in since if e["type"] == "tool_started"}
    interrupted = any(e.get("interrupted") for e in since)
    for call in reply["tool_calls"][_count(since, "tool_result"):]:
        if interrupted:
            log.append(task_id, "tool_result", id=call["id"],
                       output="not run: an earlier command was interrupted")
        elif call["id"] in started and call["name"] == "run_command":
            interrupted = True
            log.append(task_id, "tool_result", id=call["id"], interrupted=True,
                       output="interrupted: this command was running when the work stopped, so it may have "
                              "run in part or in full. Check its effects before running it again.")
        elif call["name"] == "declare_tests" and testing.command is not None and call["id"] in started:
            log.append(task_id, "tool_result", id=call["id"], output=testing.declared())
        else:  # never started, or safe to repeat
            _step(task_id, log, sandbox, testing, call)


def _step(task_id, log, sandbox, testing, call):
    log.append(task_id, "tool_started", id=call["id"])
    output = _cut(_use(sandbox, testing, call))
    if call.get("name") != "read_file":
        try:
            testing.checkpoint()  # before the result: a step recorded as done has its changes saved
        except Interrupted:
            raise
        except Exception as error:  # often the agent's own doing, which it can then undo
            output += f"\nwarning: your changes could not be saved, undo what prevents it: {error}"
    log.append(task_id, "tool_result", id=call["id"], output=output)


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
        elif event["type"] == "restored":
            messages.append({"role": "user", "text": RESTORED})
        elif event["type"] == "feedback":
            messages.append({"role": "user", "text": f"Not done yet. {event['text']}"})
        elif event["type"] == "reply":
            messages.append({"role": "assistant", "text": event["text"], "tool_calls": event["tool_calls"]})
        elif event["type"] == "tool_result":
            messages.append({"role": "tool", "id": event["id"], "output": event["output"]})
    return messages
