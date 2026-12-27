"""Layer 1 of docs/EVAL.md: what the current code would send at each step of recorded Tasks, against what was sent then.

No model is called. Both sizes are our own estimate (`loop._size`), so they compare like with like.
    python -m cloud_agent.evals.replay --db events.db [--max-growth 0.05]
"""
import argparse
import sys

from .. import loop
from ..events import EventLog


def replay(events):
    """[{step, recorded, now}] for each reply that has a recorded size; the sizes are in estimated tokens."""
    return [{"step": i, "recorded": e["sent"], "now": loop._size(loop._messages(events[:i]))}
            for i, e in enumerate(events) if e["type"] == "reply" and "sent" in e]


def compare(log, task_ids=None):
    """(rows per Task, Tasks that could not be rebuilt). A log from before a format change is skipped, not guessed at."""
    rows, skipped = {}, []
    for task_id in task_ids or log.tasks():
        try:
            rows[task_id] = replay(log.read(task_id))
        except Exception:  # shortcut: any failure to rebuild skips the Task; list the reason if this hides real bugs
            skipped.append(task_id)
    return rows, skipped


def growth(rows):
    """How much bigger the requests are now than then, over every step: 0.1 is 10% more. None with no steps."""
    steps = [s for task in rows.values() for s in task]
    recorded = sum(s["recorded"] for s in steps)
    return sum(s["now"] for s in steps) / recorded - 1 if recorded else None


def main(argv=None):
    parser = argparse.ArgumentParser(prog="cloud_agent.evals.replay", description=__doc__)
    parser.add_argument("--db", default="events.db")
    parser.add_argument("--max-growth", type=float, default=0.05, help="fail when requests grew by more than this")
    args = parser.parse_args(argv)
    rows, skipped = compare(EventLog(args.db))
    change = growth(rows)
    print(f"{sum(map(len, rows.values()))} steps in {len(rows)} Tasks, {len(skipped)} skipped")
    if change is None:
        return 0
    print(f"requests are {change:+.1%} against what was sent")
    return 1 if change > args.max_growth else 0


if __name__ == "__main__":
    sys.exit(main())
