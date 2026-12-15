# 05: Task insights for the Owner

**What to build:** JSON endpoint and view of one Task's insights, visible only to its Owner.

**Blocked by:** 02, 03

**Status:** done

**Spec:** `../spec.md`

- [x] Watchers and other Teammates get nothing
- [x] Endpoint and view show cost, tokens, cache hit, duration, errors, approvals, compactions and Task outcome

Notes:
- `GET /api/tasks/<id>/insights` returns `TaskService.figures` to the Task's Owner; anyone else, watchers included, gets 404 (`tests/test_task_insights.py`).
- A new Insights pane (`web/components/panes/InsightsPane.tsx`, chart icon in the Panes toolbar, shown only to the Owner): estimated cost with its price date and source, or tokens only when no price is known; outcome; steps, time, tokens in/out, cache hits, tool calls and errors, approvals, compactions. It refreshes every 4 s while the Task runs.
- Checked in the browser against a scripted Task on a scratch Host (tokens-only case, outcome "waiting for a decision"). The cost case (a Provider with a priced model) was not looked at in the browser, only in tests. `npm run build` was run, so `cloud_agent/static` is rebuilt.
