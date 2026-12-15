"""What leaves the model's history to save room: outdated file reads, old long outputs and old screenshots.

The Event log keeps everything. A "pruned" event says how far the removal reaches, so that every later request
leaves out exactly the same, and the Provider's cache of the history holds between prunings.
"""
import posixpath

from . import repos
from .changes import by_file

# outputs longer than this are worth removing at a compaction
LONG = 2_000
# the results of this many latest replies are never removed for being long
KEEP_REPLIES = 3
KEEP_IMAGES = 3
# a request may carry only so many pictures
MAX_IMAGES = 20
# a picture's weight in characters: about 1,500 tokens at loop.CHARS_PER_TOKEN
IMAGE = 3_000


def _results(events):
    """(position, event, call) for each tool result."""
    calls = {}
    for index, event in enumerate(events):
        if event["type"] == "reply":
            calls.update({call["id"]: call for call in event["tool_calls"]})
        elif event["type"] == "tool_result":
            yield index, event, calls.get(event["id"], {"name": "", "input": {}})


def _summarised(events):
    """Results before this position are no longer sent: the latest summary stands for them."""
    return max((event["upto"] for event in events if event["type"] == "summary"), default=0)


def _path(call):
    path = call["input"].get("path")
    return posixpath.normpath(path) if isinstance(path, str) else None


# shortcut: every step reads all saved patches again; remember them per Task if long Tasks get slow
def _changes(events):
    """{path: positions at which it changed}, from the saved patches, the agent's writes and rejected edits."""
    folders = dict(repos.of(events[0])) if events and events[0].get("attach") else {}
    changed, patches = {}, {}

    def note(path, index):
        changed.setdefault(posixpath.normpath(path), []).append(index)

    for index, event in enumerate(events):
        folder = folders.get(event.get("repo", events[0]["repo"]), "")  # no repo named means the primary one
        if event["type"] == "checkpoint":
            old, new = patches.get(folder, {}), by_file(event["patch"])
            for path in {*old, *new}:
                if old.get(path) != new.get(path):
                    note(posixpath.join(folder, path), index)
            patches[folder] = new
        elif event["type"] == "reverted":
            note(event["path"], index)
        elif event["type"] == "dropped" or (event["type"] == "finished" and event.get("pull_request")):
            patches = {}  # on the branch now, or given up: the next patch starts from there
    # check tests and ignored files are in no patch
    for index, event, call in _results(events):
        if call["name"] in ("write_file", "write_check_test") and event["output"] == "written" and _path(call):
            note(_path(call), index)
    return changed


def _stale(events, upto):
    """{position: path} of the reads before upto of a file that changed afterwards, also before upto."""
    changed = _changes(events)
    return {index: _path(call) for index, event, call in _results(events)
            if index < upto and call["name"] == "read_file" and _path(call)
            and not event["output"].startswith("error:")  # a failed read showed nothing
            and any(index < at < upto for at in changed.get(_path(call), ()))}


def replacements(events):
    """{position of a tool result: what to send in place of its parts}, as the "pruned" events so far say."""
    marks = [event for event in events if event["type"] == "pruned"]
    if not marks:
        return {}
    upto = max(mark["upto"] for mark in marks)
    long_upto = max((mark["upto"] for mark in marks if mark["compact"]), default=0)
    images_before = max(mark["images_before"] for mark in marks)
    refs = {index: ref for mark in marks for index, ref in mark["refs"].items()}
    stale = _stale(events, upto)
    out = {}
    for index, event, call in _results(events):
        size, text = len(event["output"]), None
        if index in stale:
            # says the read worked: a bare "outdated" was taken by a model for what the read had returned
            text = (f"[this read worked and showed you {stale[index]}. That copy is left out now because the file "
                    "was changed afterwards. Read it again if you need it]")
        elif index < long_upto and size > LONG:
            if call["name"] == "read_file":
                text = f"[{size} characters of a file left out to save room: read it again if you need it]"
            elif call["name"] in ("fetch_output", "search_context", "read_context"):
                text = f"[{size} characters left out to save room: call {call['name']} again if you need them]"
            elif str(index) in refs:
                text = (f"[{size} characters left out to save room. fetch_output with ref "
                        f'"{refs[str(index)]}" and start "0" shows them]')
        if text:
            out[index] = {"output": text}
        if index < images_before and event.get("image"):
            said = out.get(index, {}).get("output", event["output"])
            out[index] = {"output": said + " [an earlier screenshot is left out]", "image": None}
    return out


def _images_before(events):
    pictures = [index for index, event, _ in _results(events) if event.get("image")]
    return pictures[-KEEP_IMAGES] if len(pictures) > KEEP_IMAGES else 0


def due(events, enough):
    """A mark to add between compactions, once what is outdated and still sent exceeds `enough` characters."""
    gone = replacements(events)
    images_before = _images_before(events)
    stale = _stale(events, len(events))
    summarised = _summarised(events)
    outdated, pictures = 0, 0
    for index, event, _ in _results(events):
        if index < summarised:
            continue
        if index in stale and index not in gone:
            outdated += len(event["output"])
        if index < images_before and event.get("image") and "image" not in gone.get(index, {}):
            pictures += 1
    if outdated + pictures * IMAGE <= enough and pictures <= MAX_IMAGES - KEEP_IMAGES:
        return None
    return {"upto": len(events), "compact": False, "images_before": images_before, "refs": {}}


def for_compaction(task_id, log, events):
    """A mark that removes all that may be removed, or None if there is nothing left to remove."""
    replies = [index for index, event in enumerate(events) if event["type"] == "reply"]
    if not replies:
        return None
    upto = replies[-KEEP_REPLIES:][0]
    gone, refs = replacements(events), {}
    summarised = _summarised(events)
    for index, event, call in _results(events):
        if summarised <= index < upto and index not in gone and len(event["output"]) > LONG \
                and call["name"] not in ("read_file", "fetch_output", "search_context", "read_context"):
            # an output that was cut is already saved whole
            refs[str(index)] = f"out-{event.get('saved') or log.save_output(task_id, event['output'])}"
    mark = {"upto": upto, "compact": True, "images_before": _images_before(events), "refs": refs}
    after = replacements(events + [{"type": "pruned", **mark}])
    return mark if any(index >= summarised and after[index] != gone.get(index) for index in after) else None
