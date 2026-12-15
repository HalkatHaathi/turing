# Observability: spec

**Goal:** Understand how the agent is used, what it costs, how it fails and what it earns, without ever recording what a Task says or contains. Terms are in `GLOSSARY.md`; the decision is in `docs/adr/0016-*`.

## Decisions
- Audiences: **Owner** (Task insights), **Admin** (Host insights, `ADMIN_EMAILS`, separate from `BOOTSTRAP_EMAILS`; the address lives only in `.env`), and the business through a weekly digest and CSV export. Central measure: **Task outcome**.
- Task outcome comes from polling each PR's state on GitHub every 10 minutes: merged with no human follow-up commits is full success.
- Storage: separate SQLite file; per-minute counters, raw 90 days, daily rollups 13 months. Survives deleting a Task.
- Privacy: metadata only. Teammates are opaque keyed-hash IDs; logins are looked up at display time, for the Admin only. Error kinds and status codes, never messages. Slack messages carry kind, numbers and a link only (no title, repository, file name or error text).
- Cost: tokens always; money only where a price is known. Price comes from one named public price list, fetched when a Provider is added and refreshed weekly, stored with its date, overridable, labelled estimated.
- Integrations (GitHub, browser, Docker Sandbox, Qdrant and embeddings, Providers, Connectors, sign-in) report through one record: `{integration, operation, duration, outcome, error kind}`, written at the seams.
- Sign-in sessions: count, length, active Teammates per day/week, auth failures by kind.
- Surfaces: JSON endpoints first (`/api/insights/...`), then views over them. Optional OTLP exporter behind an env var.
- Alerts: **Alert rules** (metric, comparison, level, window, audience) over a fixed catalogue; the Admin edits levels and windows; Owners get Task-level rules only, opt in per event type. Slack incoming webhooks: admin's in env, each Owner's in Settings (encrypted, with a test button). Checked once a minute in the Host's process; fire after 2 bad checks in a row; one recovery message; muted for an hour unless worse; minimum sample size per rule. Interval is the setting `ALERT_CHECK_SECONDS` (default 60).
- Default rules: integration success below 95% over 15 min (down = 0 of at least 3 in 5 min); Provider errors above 10% or p95 reply above 60 s; Sandbox start failures above 5% or p95 start above 90 s; cache hit below 30%; runaway Task (cost, tokens or steps over limit without tool progress; compactions above N); running Tasks at maximum over 10 min; any interrupted Task; `pr_failed` or `base_moved` above 20% a day; merged-without-edits below 40% over 7 days; Risky-command rejections above 50% or approval waiting over 10 min; more than 5 sign-in failures in 10 min; outputs above 80% of the Host limit; price list older than 14 days; daily spend over budget. Levels are placeholders to tune after a week of data.
- Tests: fakes and a fake clock; every rule tested to fire, recover and mute; a test that fails if any stored metric or Slack message contains Task text, a repository name or an email.

## Out of scope for now
Hosted observability vendor, per-Teammate Slack DMs through a bot app, free-form metric queries, browser-pane usage traces.
