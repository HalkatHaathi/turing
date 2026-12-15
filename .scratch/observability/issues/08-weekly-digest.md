# 08: Weekly digest

**What to build:** A Monday-morning Slack digest to the Admin: Tasks, Task outcome mix, cost per Task and per merged PR, active Teammates, top failing integration.

**Blocked by:** 06, 07

**Status:** done

**Spec:** `../spec.md`

- [x] Metadata only
- [x] Skipped if no webhook is set

Notes:
- `Alerts.weekly` (called from the same check as the rules) sends `Alerts.digest` to `SLACK_ADMIN_WEBHOOK` on Monday from 8 in the host's local time, once per day (kept in `<db>.alerts`, so a restart does not repeat it). A failed send is tried again on the next check.
- It reuses `host_insights.summary` for the last 7 days; only counts and a plain-word integration name. No Teammate names.
- Not done: the Admin cannot choose the day or hour; the time zone is the Host's. Not tried against real Slack.
