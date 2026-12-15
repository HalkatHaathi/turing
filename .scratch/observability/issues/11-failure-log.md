# 11: Failure log

**What to build:** Record failed calls and Tasks with a locally filtered, model-checked message; Owner and Admin views.

**Status:** done

**Spec:** `../spec.md`, ADR 0017

Notes:
- `cloud_agent/failures.py`: `scrub` (local filter, tested on tokens, emails, URLs, paths, IPs, repo names, random strings), `model_check` (short prompt; answer filtered again; NONE, errors or odd answers keep the kind only), `FailureLog` (`<db>.failures`; groups by person, integration, operation, kind and message shape; 30 days, 500 groups, 20 checks an hour; people stored as opaque ids; nothing unchecked is stored, the cleaned text waits in memory).
- The check runs on the Provider of the person it happened to; with no person (Host-wide failures) on the first Admin who has a Provider; none, kind only. The check's own failures are not logged.
- Failures come from `insights.timed` (every integration but `slack`, `model`, `task`, `signin`) with the person and Task from `insights.working_for` (set around a Task's work and the PR poll), and from a failed or interrupted Task.
- API: `GET /api/failures` (own), `GET /api/insights/failures` (Admin, no Task ids), and `failures` in `/api/tasks/<id>/insights`. UI: "What failed" in the Task insights pane and on Host insights.
- Not done: no UI for an Owner's failures outside a Task (the endpoint exists); the model is the first Provider of the person, not the one the Task used; sign-in failures keep only their kind.

Update: the check is now Jev through OpenRouter (`failures.jev_check`): one `noul` question on the filtered text, dropped at 0.5 or more, fail closed on any error, counted as the `jev` integration. It is used when `CLOUD_AGENT_BASE_URL` is OpenRouter; otherwise the per-person Provider rewrite is the fallback. Tried for real: clean messages and ones with placeholders kept; messages with a name, a username or a password in prose (which the local filter does not catch) dropped; a bad key kept the kind only.
