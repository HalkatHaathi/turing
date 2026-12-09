# 04: Pruning outdated content

**What to build:** Outdated and bulky content is removed from what the model is sent, before any summary is paid for.

**Blocked by:** 01, 03

**Status:** done

**Spec:** `../spec.md`, stories 49

- [x] Reads of a file that later changed become a one-line placeholder
- [x] Compaction first drops outdated reads, old screenshots and old long outputs (leaving a `fetch_output` reference), and summarises only if still above 25%
- [x] Between compactions, pruning runs only once outdated text exceeds 10% of the window
- [x] The Event log is not changed, and calls and their results stay paired

Notes: outputs over 2,000 characters older than the last 3 replies count as bulky. Screenshots are no longer capped at 3: old ones go in batches, with never more than 20 in a request. Only `read_file` results are recognised as outdated, not files printed by a command; a command changing an ignored file or a check test is not noticed.
