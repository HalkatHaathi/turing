# 12: OTLP logs and Slack reason

**What to build:** Send structured failure fields to Grafana as OTLP logs and put the checked reason in the Admin's alerts.

**Status:** done

**Spec:** `../spec.md`, ADR 0017

Notes: the exporter sends one OTLP log record per failure group that changed (`/v1/logs`: integration, operation, kind, count; never the message). The Admin's Slack alerts for an integration carry its latest checked reason, with `< > &` swapped so Slack shows no mention or link; an Owner's alerts and recoveries carry none.
