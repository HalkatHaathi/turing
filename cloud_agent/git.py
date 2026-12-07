"""git, as run inside a Sandbox."""
import shlex

from .loop import NeedsPerson

TIMEOUT = 600


# an index of our own, so that saving a Checkpoint leaves what the agent sees as staged alone
_OWN_INDEX = ".git/checkpoint-index"
_SAVED = ".git/checkpoint.patch"


def git(sandbox, args, index=None):
    # stderr is dropped so that git's warnings never become part of a patch
    prefix = f"GIT_INDEX_FILE={index} " if index else ""
    code, output = sandbox.run(f"{prefix}git {args} 2>/dev/null", timeout=TIMEOUT)
    if code:
        raise RuntimeError(f"`git {args}` failed in the sandbox with exit code {code}")
    return output


def patch_since(sandbox, base):
    git(sandbox, "add -A")
    return _diff(sandbox, base)


def snapshot(sandbox, base, ignored_too=()):
    """Everything changed since base, including the named files even where git ignores them."""
    # -p keeps the time stamp git relies on to notice recent edits
    code, output = sandbox.run(f"cp -p .git/index {_OWN_INDEX}")
    if code:
        raise RuntimeError(f"no Checkpoint could be made: {output}")
    git(sandbox, "add -A", _OWN_INDEX)
    for path in ignored_too:
        sandbox.run(f"GIT_INDEX_FILE={_OWN_INDEX} git add -f -- {shlex.quote(path)}")  # may be gone
    return _diff(sandbox, base, _OWN_INDEX)


def restore(sandbox, patch):
    sandbox.write_file(_SAVED, patch)
    # into the index too, or files git ignores would drop out of every later patch
    code, output = sandbox.run(f"git apply --index --binary --whitespace=nowarn {_SAVED}", timeout=TIMEOUT)
    if code:
        raise NeedsPerson(f"the saved changes no longer apply, perhaps because setup differs: {output[-2000:]}")


def _diff(sandbox, base, index=None):
    # settings made in the Sandbox must not reshape the patch: without prefixes it applies to other files
    return git(sandbox, "-c core.quotepath=off diff --cached --no-renames --binary --no-ext-diff --no-textconv --no-color "
                        f"--src-prefix=a/ --dst-prefix=b/ -U3 --submodule=short {base}", index)


def paths(sandbox, revisions):
    """Files that differ between two trees, or between one tree and what is staged."""
    cached = "--cached " if " " not in revisions else ""
    output = git(sandbox, f"diff {cached}--name-only --no-renames -z {revisions}")
    return set(filter(None, output.split("\0")))
