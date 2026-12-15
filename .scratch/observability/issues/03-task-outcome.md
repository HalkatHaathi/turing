# 03: Task outcome from PR polling

**What to build:** Poll each opened PR every 10 minutes and record merged, merged after human commits, closed unmerged or left open.

**Blocked by:** 01

**Status:** done

**Spec:** `../spec.md`

- [x] Polling stops once a PR is merged or closed
- [x] A Task that fails before any PR has the failed outcome
- [x] Polling honours the Teammate's own GitHub login

Notes:
- `TaskService.poll_pull_requests` runs from the sweeper (web Host only) every 30 s, and asks about each watched PR as its Task's Owner: every 10 minutes for 2 days, then hourly, and not after 30 days. A merge or close is written to the Event log (`pr_merged` with `human_commits`, `pr_closed`) and counted in the Insights (`task` / `pr`: merged_clean, merged_edited, closed). Hand edits pushed count as human commits.
- Watched PRs are a small table in the Event log (`open_prs`), so a poll never reads every Task. A PR is watched from the time it is opened by this version: PRs opened before it are not backfilled.
- `loop.task_outcome(events)`: merged_clean, merged_edited (a person's commits, or one of several PRs closed), closed, open, failed, no_changes; None while going or for a question. It is `outcome` in `TaskService.figures`. Failed and other endings are also counted at the finish (`task` / `finished`).
- GitHub: `pull_request_state` asks one call for the PR and, once ended, one for its commits. Human commits are those not authored as the agent's email.
- A PR that stays open past a month shows as "open" and is no longer asked about.
