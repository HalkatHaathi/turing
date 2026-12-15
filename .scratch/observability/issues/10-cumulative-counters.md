# 10: Cumulative OTLP counters

**What to build:** Send running totals instead of deltas so Grafana Cloud takes them.

**Status:** done

**Spec:** `../spec.md`, ADR 0017

Notes: `Exporter` keeps running totals in memory (start time = process start) and sends cumulative sums, so Grafana Cloud takes them. A failed send adds nothing to the totals. Not tried against Grafana Cloud itself.
