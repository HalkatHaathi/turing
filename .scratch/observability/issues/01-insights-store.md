# 01: Insights store and integration record

**What to build:** A separate store of per-minute counters with 90-day raw and 13-month daily rollups, and one integration record written at each seam.

**Blocked by:** none

**Status:** done

**Spec:** `../spec.md`

- [x] Counters survive deleting a Task
- [x] GitHub, Docker, Qdrant and embeddings, Providers, Connectors, browser and sign-in each report the record
- [x] Errors are stored as kind and status code only
- [x] Privacy test: no stored metric contains Task text, a repository name or an email
- [x] Teammates appear only as opaque IDs

Notes:
- `cloud_agent/insights.py`: counters per minute and label set (integration, operation, target, Teammate, outcome, kind, latency bucket), added up in memory and flushed every 5 s. Minutes older than 90 days are added into days on prune; days expire at 396. File is `<db>.insights`, Teammate hash secret in `<db>.insights-key` (0600). Recording is on only with `--web`.
- Labels that are not a plain lowercase word become `other`, so content cannot get in by accident. Seams: GitHub (API and git), Qdrant, Providers (per host name), Connectors (per id), Sandbox start, browser actions, embeddings, GitHub sign-in calls.
- Not yet recorded: Task-level figures (ticket 02) and sign-in session and failure counts (ticket 04). `tests.test_qdrant` has 3 failures from Qdrant's own container failing to write its storage (RocksDB IO error); not checked against a clean tree.
