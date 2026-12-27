"""Layer 2 of docs/EVAL.md: Aider polyglot exercises through the real loop, scored by the exercise's own tests.

    git clone --depth 1 https://github.com/Aider-AI/polyglot-benchmark
    python -m cloud_agent.evals.polyglot gold --data polyglot-benchmark --n 5
    python -m cloud_agent.evals.polyglot run  --data polyglot-benchmark --n 30 --out results.jsonl \
        --env-file gemini.env --model gemini-3.5-flash

Only the Python exercises are used: the Sandbox has Python 3.11 and no Go, Rust, Java or C++ toolchain. `gold` proves the
scorer: the exercise's own example solution must pass and the untouched stub must fail, before any model is paid for.
"""
import argparse
import json
import os
import random
import subprocess
import tempfile
import time
from pathlib import Path

from ..docker_sandbox import IMAGE

GIT = ["git", "-c", "user.email=eval@local", "-c", "user.name=eval"]
TEST = "python3 -m unittest discover -p '*_test.py' 2>&1"
# shortcut: Python only (34 of Aider's 225 exercises); add a language by adding a toolchain to the Sandbox image


def exercises(root):
    """Every Python practice exercise: {name, dir, solution, test, example}, sorted by name."""
    found = []
    for config in sorted(Path(root, "python", "exercises", "practice").glob("*/.meta/config.json")):
        files = json.loads(config.read_text())["files"]
        found.append({"name": config.parent.parent.name, "dir": config.parent.parent, "solution": files["solution"],
                      "test": files["test"], "example": files.get("example", [])})
    return found


def pick(rows, n, seed=0):
    """n exercises, the same ones for the same seed."""
    return random.Random(seed).sample(rows, min(n, len(rows)))


def request(ex):
    """The text Aider gives its model: the instructions, then which files to edit."""
    docs = ex["dir"] / ".docs"
    text = "\n\n".join(p.read_text() for p in (docs / "instructions.md", docs / "instructions.append.md") if p.exists())
    names = " ".join(ex["solution"])
    return (f"{text}\n\nUse the above instructions to modify the supplied files: {names}\n"
            "Don't change the names of existing functions or classes, as they may be called by hidden tests. "
            f"The tests are in {' '.join(ex['test'])}; run them with `{TEST.split(' 2>')[0]}`.")


def _git(*args, cwd):
    done = subprocess.run([*GIT, *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"git {args[0]} failed: {done.stderr.strip()[-500:]}")
    return done.stdout


def prepare(ex, dest):
    """A one-commit repository holding the stub and the tests, and nothing from .meta (it has the answer)."""
    dest = Path(dest)
    dest.mkdir(parents=True)
    _git("init", "-q", "-b", "main", cwd=dest)
    for name in ex["solution"] + ex["test"]:
        (dest / name).write_text((ex["dir"] / name).read_text())
    _git("add", "-A", cwd=dest)
    _git("commit", "-q", "-m", "exercise", cwd=dest)
    return dest


def run_tests(ex, patch, minutes=5):
    """(exit code, output): the patch on a fresh copy, the original tests put back over it, then the tests."""
    base = Path.home() / ".cache" / "cloud-agent-eval"  # under the home folder: the Docker VM shares that, not /var/folders
    base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        repo = prepare(ex, Path(tmp) / "repo")
        if patch.strip():
            (Path(tmp) / "fix.patch").write_text(patch)
            applied = subprocess.run([*GIT, "apply", "--whitespace=nowarn", str(Path(tmp) / "fix.patch")], cwd=repo,
                                     capture_output=True, text=True)
            if applied.returncode:
                return 1, f"patch does not apply: {applied.stderr[-300:]}"
        for name in ex["test"]:  # the agent may not make its own tests easier
            (repo / name).write_text((ex["dir"] / name).read_text())
        try:
            done = subprocess.run(["docker", "run", "--rm", "--network", "none", "--memory", "2g", "-v", f"{repo}:/work", "-w", "/work",
                                   IMAGE, "bash", "-c", TEST], capture_output=True, text=True, timeout=minutes * 60)
        except subprocess.TimeoutExpired:
            return 124, "tests timed out"
        return done.returncode, done.stdout + done.stderr


def score(ex, patch):
    """(resolved, detail): the exercise's tests pass."""
    code, output = run_tests(ex, patch)
    return code == 0, "tests pass" if code == 0 else output.strip().splitlines()[-1][:200] if output.strip() else f"exit {code}"


def gold_patch(ex, tmp):
    """The diff that puts the exercise's own example solution into the stub."""
    repo = prepare(ex, Path(tmp) / ex["name"])
    for solution, example in zip(ex["solution"], ex["example"]):
        (repo / solution).write_text((ex["dir"] / example).read_text())
    return _git("diff", cwd=repo)


def make_service(db, provider):
    from .. import auth
    from ..__main__ import _GitHubs
    from ..docker_sandbox import DockerSandbox
    from ..service import TaskService
    return TaskService(db, provider, DockerSandbox, _GitHubs(f"{db}.repos", auth.Tokens(db)), max_running=1)


def solve(service, ex, work, minutes):
    """Run the agent on one exercise; return (task_id, its patch, how it ended)."""
    path = prepare(ex, Path(tempfile.mkdtemp(dir=work)) / ex["name"])  # fresh each try: a retry must not find the last one
    task_id = service.submit(str(path), request(ex), wait=False)
    deadline, ended = time.time() + minutes * 60, None
    while service.task(task_id)["status"] in ("queued", "running"):
        if service.task(task_id)["pending_approval"]:  # nobody is there to allow a Risky command
            service.approve(task_id, False)
        if time.time() > deadline:
            service.stop(task_id)
            ended = "timeout"
            deadline = float("inf")
        time.sleep(5)
    return task_id, service.changes(task_id), ended or service.task(task_id)["status"]


def record(service, task_id, ex, resolved, detail, ended, patch, seconds):
    figures = service.figures(task_id)
    config = next((e for e in service.events(task_id) if e["type"] == "config"), {})
    return {"exercise": ex["name"], "resolved": resolved, "detail": detail, "ended": ended,
            "patch_lines": len(patch.splitlines()), "seconds": round(seconds), "task_id": task_id,
            "steps": figures["steps"], "tool_calls": figures["tool_calls"], "tool_errors": figures["tool_errors"],
            "tokens": figures["tokens"], "approvals": figures["approvals"], "model": config.get("model"),
            "prompt_hash": config.get("prompt_hash")}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="cloud_agent.evals.polyglot", description=__doc__)
    parser.add_argument("command", choices=["gold", "run"])
    parser.add_argument("--data", required=True, help="a checkout of Aider-AI/polyglot-benchmark")
    parser.add_argument("--n", type=int, default=5)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--out", default="results.jsonl")
    parser.add_argument("--db", default="eval.db")
    parser.add_argument("--env-file", default="gemini.env")
    parser.add_argument("--model", default="gemini-3.5-flash")
    parser.add_argument("--base-url", default="https://generativelanguage.googleapis.com/v1beta/openai")
    parser.add_argument("--minutes", type=int, default=15, help="stop an exercise's Task after this long")
    args = parser.parse_args(argv)
    rows = pick(exercises(args.data), args.n, args.seed)
    if args.command == "gold":
        with tempfile.TemporaryDirectory() as tmp:
            for ex in rows:
                fixed, why = score(ex, gold_patch(ex, tmp))
                empty, _ = score(ex, "")
                print(f"{ex['name']}: gold {'passes' if fixed else 'FAILS'} ({why}); stub "
                      f"{'passes (BAD)' if empty else 'fails'}", flush=True)
        return 0
    from ..provider import OpenAIProvider, read_env
    service = make_service(args.db, OpenAIProvider(read_env(args.env_file)["GEMINI_API_KEY"], args.model, args.base_url))
    done = {json.loads(line)["exercise"] for line in open(args.out)} if os.path.exists(args.out) else set()
    with tempfile.TemporaryDirectory() as work:
        for ex in rows:
            if ex["name"] in done:
                continue
            for _ in range(3):  # a per-minute quota clears in a minute; a daily one does not, and ends the run below
                started = time.time()
                task_id, patch, ended = solve(service, ex, work, args.minutes)
                if ended != "paused":
                    break
                print(f"{ex['name']}: paused ({service.task(task_id)['reason'][:80]}), trying again in 90s", flush=True)
                time.sleep(90)
            if ended == "paused":  # the Provider refused or the Sandbox failed: not the agent's result, so not recorded; rerun resumes here
                print(f"{ex['name']}: paused, not recorded: {service.task(task_id)['reason'][:300]}", flush=True)
                return 1
            resolved, detail = score(ex, patch) if patch.strip() else (False, "no patch")
            with open(args.out, "a") as file:
                file.write(json.dumps(record(service, task_id, ex, resolved, detail, ended, patch, time.time() - started)) + "\n")
            print(f"{ex['name']}: {'RESOLVED' if resolved else 'not resolved'} ({ended}, {detail})", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
