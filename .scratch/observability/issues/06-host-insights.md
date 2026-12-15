# 06: Host insights for the Admin

**What to build:** Admin-only endpoint and view over all Tasks, Teammates, outcomes, cost and integration health, with a CSV export of daily rollups.

**Blocked by:** 02, 03, 04

**Status:** done

**Spec:** `../spec.md`

- [x] Admin set by ADMIN_EMAILS, not by bootstrap
- [x] Logins looked up at display time only
- [x] CSV export is one button
- [x] Integration health shows ok, degraded or down

Notes:
- Admin: `ADMIN_EMAILS` (env, comma separated; `.env.example` has it blank, `README.md` explains it) matched against the verified emails a person signed in with, in `People.is_admin`. Separate from `BOOTSTRAP_EMAILS`. With `--dev-login` and no `ADMIN_EMAILS`, the made-up `barnamoy` is the Admin so the page can be tried. `/api/me` now says `admin`.
- `GET /api/insights?days=N` (1 to 396, default 7) and `GET /api/insights/export.csv?days=N` answer 404 to anyone who is not an Admin (401 if signed out). Built by `cloud_agent/host_insights.py`: Teammates (total, active, sessions, sign-in failures, per-person Tasks/merged/hours active with the login looked up from the people list and the hashed ID never leaving), Tasks by ending and PR outcome, spend by model at list prices with cost per merged PR (models with no price are named, never counted as zero), and each integration's calls, success, p95 bucket and failure kinds.
- Health rules, to be reused by the alerts in ticket 07: down = no success in at least 3 calls in 5 minutes; degraded = success under 95% over at least 5 calls in 15 minutes; otherwise ok; "quiet" if nothing in 15 minutes.
- CSV: one row per day and label set, no Teammate; cells starting with = + - @ are prefixed with an apostrophe.
- Page `#/host` (`web/components/HostInsights.tsx`), shown in the sidebar only to an Admin; refreshes every 30 s. Looked at in the browser on a scratch Host with synthetic counters (not real traffic). `cloud_agent/static` rebuilt.
- Spend uses list prices only; a person's own price (ticket 02) is not applied at Host level.
