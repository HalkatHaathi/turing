"""Change summaries: what a step did to the files, read from patches."""


def by_file(patch):
    """A patch split into one piece per file."""
    pieces = {}
    for chunk in patch.split("\ndiff --git ")[0:] if patch else []:
        chunk = chunk.removeprefix("diff --git ")
        header = chunk.split("\n", 1)[0]
        # shortcut: a path git quotes (odd characters) or one containing " b/" is not told apart
        pieces[header[2:].rsplit(" b/", 1)[0]] = chunk.rstrip("\n")  # the last file keeps a final newline
    return pieces


def _counts(chunk):
    lines = [line for line in chunk.split("\n@@", 1)[1].split("\n")[1:]] if "\n@@" in chunk else []
    return sum(l.startswith("+") for l in lines), sum(l.startswith("-") for l in lines)


def _status(chunk):
    return "added" if "\nnew file mode" in chunk else "deleted" if "\ndeleted file mode" in chunk else "modified"


def summarize(before, after):
    """The files whose changes differ between two patches (both since the same base)."""
    old = by_file(before)
    return [{"path": path, "status": _status(chunk), "added": _counts(chunk)[0], "removed": _counts(chunk)[1]}
            for path, chunk in by_file(after).items() if old.get(path) != chunk]


def unreviewed(events, patch):
    """(path, added, removed) of edits made in review mode that nobody accepted and that are in the patch."""
    waiting = {}
    for event in events:
        if event["type"] == "change":
            waiting.update({f["path"]: True for f in event["files"]})
        elif event["type"] == "review" and event["decision"] == "accept":
            waiting.pop(event["path"], None)
        elif event["type"] == "reverted":
            waiting.pop(event["path"], None)
    files = by_file(patch)
    return [(path, *_counts(files[path])) for path in waiting if path in files]


def size(patch):
    """(lines added, lines removed) over the whole patch."""
    counts = [_counts(chunk) for chunk in by_file(patch).values()]
    return sum(a for a, _ in counts), sum(r for _, r in counts)
