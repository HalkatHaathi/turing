# 09: Optional OTLP exporter

**What to build:** Export the counters over OTLP when an env var is set, so a vendor can be added later.

**Blocked by:** 01

**Status:** done

**Spec:** `../spec.md`

- [x] Off unless configured
- [x] Exports only what the store holds, so no content

Notes:
- `cloud_agent/otlp.py`: `Exporter` posts OTLP/HTTP JSON to `<OTLP_ENDPOINT>/v1/metrics` (no new dependency), called from the same sweeper as the alerts. Three delta sums: `cloud_agent.calls`, `.seconds`, `.amount`. Teammates are left out. A failed send is retried; the cursor is not kept over a restart and at most an hour is caught up.
- Not tried against a real collector. No latency histogram is sent, only seconds in total.
