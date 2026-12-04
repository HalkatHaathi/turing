"""git, as run inside a Sandbox."""

TIMEOUT = 600


def git(sandbox, args):
    # stderr is dropped so that git's warnings never become part of a patch
    code, output = sandbox.run(f"git {args} 2>/dev/null", timeout=TIMEOUT)
    if code:
        raise RuntimeError(f"`git {args}` failed in the sandbox with exit code {code}")
    return output


def patch_since(sandbox, base):
    git(sandbox, "add -A")
    return git(sandbox, f"diff --cached --binary --no-ext-diff --no-textconv {base}")


def paths(sandbox, revisions):
    """Files that differ between two trees, or between one tree and what is staged."""
    cached = "--cached " if " " not in revisions else ""
    output = git(sandbox, f"diff {cached}--name-only --no-renames -z {revisions}")
    return set(filter(None, output.split("\0")))
