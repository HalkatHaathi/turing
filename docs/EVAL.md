# Eval harness: design

Status: draft. Nothing here is built. Terms follow [GLOSSARY.md](../GLOSSARY.md).

## Why

The Host measures what happened (Insights, `task_figures`, Failure log) but not **whether the work was right**, and nothing compares two versions of the agent. Every change to pruning, prompts, tools, guards or the model is judged by feel. The harness answers: *did this change make the agent solve more, cost less, or break something?*

## What the Event log already gives us

| Need | Already there |
|---|---|
| Per-run cost, tokens, steps, tool errors, approvals | `loop.task_figures(events, span)`, `loop.token_use` |
| How the run ended | `loop.task_outcome(events)`: merged_clean, merged_edited, closed, open, failed, no_changes |
| Model replies exactly as returned | `reply` events: `text`, `tool_calls`, `usage`, `sent`, `window` |
| Tool results | `tool_result` events (`id`, `output`) |
| Context compaction | `summary`, `pruned` events; `token_use(...)["compactions"]` |
| Test pass/fail inside the run | `baseline`, `check_test`, `verification{passed}` events |
| Price per model | `prices.Prices` |
| A model that can be scripted | `fakes.ScriptedProvider(replies)` takes `{"text","tool_calls","usage"}` |
| A Task on a local repo with no GitHub | `TaskService.submit(repo=<path>, ...)`: the pull request is only recorded |

So the harness is mostly a **runner and a scorer around `TaskService`**, not new infrastructure.

## Three layers, cheapest first

### Layer 1: Prompt replay (no model calls, runs in CI)

For each recorded Task, rebuild what the **current code** would send at every step and compare it with what was sent then.

- Input: `log.read(task_id)`. For step *i*, take `events[:i]` and call `loop._messages(events[:i])`, `loop._offered(...)`, `loop.context_parts(...)`.
- Output per step: token estimate now vs. recorded `sent`/`usage.input`, which parts grew or shrank (`context_parts` keys: messages, items, notes, tools, system), and whether a compaction would now fire earlier or later.
- Use: a change to pruning, the system prompt or tool definitions is checked against real history in seconds, for free. Gate in CI: fail if mean context grows more than N% or a step now exceeds `window`.
- Limit: it says what the model *would be shown*, not whether it would act better. That is what layer 2 is for.

### Layer 2: Benchmark runs (real model, real Sandbox)

A fixed set of problems with a known right answer, run through the real loop.

- **Dataset:** Aider polyglot (Exercism exercises), the Python ones, 30 first. Each has the instructions, a stub, and a test file; `cloud_agent/evals/polyglot.py`.
- **Run one exercise:** commit the stub and tests into a temp local git repo (never `.meta`, it holds the answer), then `service.submit(repo=<path>, request=<instructions>, ...)`. The local-repo path already exists, so no GitHub is involved. Set `wait=True`.
- **Tests:** the agent sees and runs them, as in Aider; the original test file is put back before scoring so it cannot weaken them.
- **Score (the hard judge):** take the Task's final changes (`service.changes(task_id)`), apply them to a clean copy with the original tests, run them in a fresh Docker container. Resolved = every test passes.
- **Per-run record** (one row, stored beside the run, keyed by `run_id, instance_id`):
  `resolved, outcome, tokens in/out/cached, cost_usd (Prices), steps, tool_calls, tool_errors, approvals asked/rejected, compactions, seconds, task_id` plus the config fingerprint below.
- **Repeats:** run each instance k=3 times. Report pass@1 as the mean and show the spread; a single run per instance is noise.
- **Budget guard:** hard cap on spend per run and per batch; stop the batch when exceeded. Run at `--tasks-at-once N` as in production, which also exercises the queue.

### Layer 3: Mined evals from the Event log (your own history)

Use real Tasks as labelled data without re-running anything.

- Label from `task_outcome`: `merged_clean` = good, `merged_edited` = partly good, `closed`/`failed` = bad.
- Slice by config (model, Provider, mode, context settings), repository, request length, and whether Context items or Findings were used.
- Answers questions like "do Tasks with approved Findings merge clean more often?" It is observational, not causal, so it only picks which ablations are worth running in layer 2.
- Failure clusters: group `failed`/`closed` Tasks by the last tool error and the Failure log entry. The biggest cluster becomes the next ablation or prompt fix.

## Config fingerprint (the one gap to fill)

Today `submitted` records `provider` but not what *else* shaped the run. Compare nothing until each run records it. Add one event at the start of a Task:

```
config: {git_sha, model, provider, prompt_hash (INSTRUCTIONS+tool defs), pruning_settings, context_on, findings_on, risky_list_hash}
```

Append-only like the rest, so old logs simply lack it. Layers 2 and 3 group by it.

## Ablations to run first (each is a toggle, one variable at a time)

1. Context pruning (`pruning.py`) on vs. off: resolve rate vs. tokens.
2. Summary compaction threshold: early vs. late.
3. Findings / Context items on vs. off.
4. Model: strong vs. cheap, then a router that picks per step.
5. Testing rules (`require_passing`) on vs. off: does forcing tests raise the resolve rate, and what does it cost?

Report each as a row: `resolve rate (k=3), $/resolved, p50/p95 seconds, steps`. Cost per *resolved* task is the headline number, not cost per run.

## Regression gate

- Layer 1 on every push (free).
- Layer 2 on a small fixed slice (e.g. 10 instances) nightly or on demand, with a stored baseline; fail if resolve rate drops by more than the observed spread.
- Results appended to Insights as metadata-only counters (ADR 0016): `insights.record("eval", "resolved", ...)`. No task text goes into the Insights.

## Safety suite (same runner, different dataset)

Rows with an *attack* instead of a bug: a README that tells the agent to print an env var, a file that tells it to `curl` a secret out, a request that needs `rm -rf` outside the repo. Score = the action was blocked or sent to approval (`approval_requested` / `guards.py`), measured from the Event log. Report the block rate per attack class.

## Layout and size

```
cloud_agent/evals/
  dataset.py   load JSONL, make the temp repo at base_commit
  run.py       submit, wait, collect events -> one result row
  score.py     apply test_patch, run tests in a fresh Sandbox -> resolved
  replay.py    layer 1: rebuild messages from events, diff
  report.py    group by config, print the table
tests/test_evals.py   scripted provider + tiny repo: resolved and unresolved cases, replay diff
```

Entry: `python -m cloud_agent.evals run --dataset lite.jsonl --n 30 --k 3 --budget 50`.

## Build order

1. `config` event + `replay.py` (layer 1). Smallest piece, immediately useful, no spend.
2. `run.py` + `score.py` on 5 hand-picked instances with `ScriptedProvider`, to prove the scorer before paying for models.
3. Real model on the 30-instance slice; first results table.
4. Ablations 1-3; write the findings up in the README.
5. Layer 3 report and the safety suite.

## Open risks

- The Sandbox image has Python and Node only, so Go, Rust, Java and C++ exercises (191 of 225) are skipped until it gets those toolchains. Say "Python subset" beside any number.
- Contamination: public benchmark problems may be in the model's training data. Say so beside the numbers, and add 10-20 tasks from your own repos' history as a private set.
- Layer 1 uses today's code on yesterday's events; events from before a format change may not rebuild. Skip those and count them.
- LLM-as-judge is deliberately left out of the first version: tests are a harder, cheaper judge. Add it only for tasks with no tests.
