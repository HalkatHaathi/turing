"""Commands that may outlive the step that started them, using only a Sandbox's `run`.

A job is {"pid": its process group, "dir": a folder in the Sandbox holding "out" and, once ended, "code"}.
"""
import shlex


def _sh(sandbox, script):
    return sandbox.run(f"bash -c {shlex.quote(script)}")


def start(sandbox, command):
    # set -m gives the job its own process group, so that all it started can be stopped together
    code, output = _sh(sandbox, 'd=$(mktemp -d) || exit 1; set -m; '
                       f'{{ bash -c {shlex.quote(command)} >"$d/out" 2>&1; echo $? >"$d/c"; mv "$d/c" "$d/code"; }} '
                       '</dev/null >/dev/null 2>&1 & echo "$! $d"')
    if code:
        raise RuntimeError(f"the command could not be started: {output[-300:]}")
    pid, folder = output.strip().split(" ", 1)
    return {"pid": int(pid), "dir": folder}


def wait(sandbox, job, seconds=0):
    """Its exit code, waiting up to `seconds` for it; None while it is still running."""
    done, alive = f'[ -f {shlex.quote(job["dir"])}/code ]', f'kill -0 {int(job["pid"])} 2>/dev/null'
    _, output = _sh(sandbox, f'i=0; while ! {done} && {alive} && [ $i -lt {int(seconds * 10)} ]; do sleep 0.1; '
                    f'i=$((i+1)); done; if {done}; then cat {shlex.quote(job["dir"])}/code; elif {alive}; then '
                    f'echo running; elif {done}; then cat {shlex.quote(job["dir"])}/code; else echo 137; fi')
    return None if output.strip() == "running" else int(output.strip())


def output(sandbox, job, last=None):
    """What it has printed: all of it, or the last `last` bytes."""
    path = shlex.quote(job["dir"] + "/out")
    return sandbox.run(f"tail -c {int(last)} {path}" if last else f"cat {path}")[1]


def kill(sandbox, job):
    # only where its folder is: in a newer Sandbox the same number is some other process
    folder = shlex.quote(job["dir"])
    _sh(sandbox, f'[ -d {folder} ] && [ ! -f {folder}/code ] && kill -9 -- -{int(job["pid"])} 2>/dev/null; true')


def remove(sandbox, job):
    sandbox.run(f"rm -rf {shlex.quote(job['dir'])}")
