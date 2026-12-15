# 07: Alert rules and Slack delivery

**What to build:** A fixed catalogue of Alert rules, an evaluator run each minute, and Slack incoming webhooks for the Admin (env) and each Owner (Settings, encrypted, with a test button).

**Blocked by:** 01, 05, 06

**Status:** done

**Spec:** `../spec.md`

- [x] Fires after 2 bad checks, sends one recovery message, mutes for an hour unless worse
- [x] Minimum sample size per rule; interval set by ALERT_CHECK_SECONDS
- [x] Admin edits levels and windows; Owners get Task-level rules and opt in per event type
- [x] Messages carry kind, numbers and a link only
- [x] Every rule tested to fire, recover and mute

Notes:
- `cloud_agent/alerts.py`: `RULES` catalogue (16 Host rules for the Admin, 6 for Owners: 4 level rules per Task and 2 event kinds), `Alerts` (state in `<db>.alerts`: rule edits, encrypted per-person hooks, per rule/subject firing state). Fires after 2 bad checks, one recovery message, mute 1 hour unless 1.5x worse, a minimum sample size per rule. Messages are a kind, numbers, a plain word and a link; free text is reduced by `insights.word`.
- Evaluation: `TaskService._sweeper` calls `alerts.tick()` every 30 s; it evaluates once per `ALERT_CHECK_SECONDS` (default 60, min 10). Reads only counters from the Insights store plus `TaskService.probe`, which looks only at Tasks with an event in the last hour (an index `events_by_time` was added), so cost does not grow with every Task there has been. Queue saturation is measured by how long every slot has been busy.
- New counters: `event/{interrupted,pr_failed,base_moved,approval_requested,approval}` from `EventLog.append`; `slack/post` from the sender (never alerted on).
- Env: `SLACK_ADMIN_WEBHOOK` (checked at start-up to be a Slack incoming webhook address), `ALERT_CHECK_SECONDS`. Only `https://hooks.slack.com/services/...` addresses are ever posted to; redirects are refused.
- Endpoints: `GET /api/alerts`; `POST /api/alerts/rule|hook|test`. Host rules and the Host test are Admin only (404 for others); a hook is never sent back, only whether one is set.
- UI: "Slack alerts" in Settings (webhook, Send test alert, Remove, the person's rules) and "Alert rules" at the foot of Host insights (enable, level, window).
- `daily_spend` has no default level: off until the Admin sets a budget. Levels are starting guesses to tune.
- Owner events (`task_finished`, `pr_ended`) are sent as they happen, not on the check; a Task's cost level uses list or the person's own price.
- Not done / not checked: no real Slack post was made (only a fake sender in tests; the live Slack call is untested); alert state of a rule resets when its level is changed; a single Host process is assumed (two would both send); the Admin cannot yet mute a rule for a time, only switch it off.

Update (Owner Sandbox rules): three new Owner rules, said the moment they happen and not on the check. `sandbox_failed` (the Sandbox could not start; kind of error only; once an hour per Task though it is tried again), `sandbox_lost` (the Task was interrupted because the Host or Sandbox stopped, and is being resumed; once per 10 minutes per Task), and `task_sandbox_slow` (a Sandbox took longer than the person's level to start, default 120 s, a level they edit in Settings). Messages hold a kind, a number and a link. Hooks are in `TaskService._sandbox` and `_drive`; `Alerts.notify` gained `value` (compared with the level) and `mute`. Not done: batching of many Tasks into one message, and an alert for a Sandbox removed for being idle (it happens for every finished Task, so it would only be noise).
