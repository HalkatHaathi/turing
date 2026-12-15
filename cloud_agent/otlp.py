"""Optional export of the Insights counters over OTLP/HTTP (JSON), so that a vendor's dashboards can be added later.

Off unless OTLP_ENDPOINT is set. It sends only what the store holds: kinds, counts, seconds and amounts, with no Teammate
and no content. Each round adds the whole minutes since the last round that was taken to running totals, and sends the
totals (cumulative sums, which Prometheus-style backends such as Grafana Cloud take); they start again at a restart.
"""
import json
import time
import urllib.request

from . import insights

MAX_BACKLOG = 3600  # a vendor that was away for longer than this misses the older minutes; shortcut: no queue on disk


def _attrs(**values):
    return [{"key": k, "value": {"stringValue": v}} for k, v in values.items() if v]


class Exporter:
    def __init__(self, store, endpoint, headers=None, interval=60, clock=time.time, send=None, failures=None):
        if not endpoint.startswith(("http://", "https://")):
            raise ValueError("OTLP_ENDPOINT must be an http(s) address")
        self.store, self.url, self.headers = store, endpoint.rstrip("/") + "/v1/metrics", headers or {}
        self.interval, self.clock, self.send = interval, clock, send or self._post
        self.cursor = int(clock()) // 60 * 60  # from the next whole minute on; shortcut: not kept over a restart
        self.last, self.started, self.totals = 0.0, int(clock()), {}
        self.failures, self.logged = failures, clock()  # the Failure log, for the logs; shortcut: not kept over a restart

    def tick(self, now=None):
        now = self.clock() if now is None else now
        if now - self.last < self.interval:
            return
        self.last = now
        end = int(now) // 60 * 60  # whole minutes only: a counter still filling is sent next time
        start = max(self.cursor, end - MAX_BACKLOG)
        if end <= start:
            return
        added = {}
        for r in self.store.read(start, end):
            key = (r["integration"], r["operation"], r["target"], r["outcome"], r["kind"])
            calls, seconds, amount = added.get(key, (0, 0.0, 0.0))
            added[key] = (calls + r["calls"], seconds + r["seconds"], amount + (r["amount"] or 0))
        body = self.payload(end, {k: tuple(a + b for a, b in zip(self.totals.get(k, (0, 0.0, 0.0)), v))
                                  for k, v in {**{k: (0, 0.0, 0.0) for k in self.totals}, **added}.items()})
        if body is not None:
            self.send(self.url, json.dumps(body).encode(), self.headers)
            for k, v in added.items():  # only once the send was taken: a failed one is added again next time
                self.totals[k] = tuple(a + b for a, b in zip(self.totals.get(k, (0, 0.0, 0.0)), v))
        self.cursor = end  # not reached when the send raised: the same minutes are sent again
        self.send_logs(now)

    def send_logs(self, now):
        """One log record for each failure group that changed since the last round: what failed and how, never the message."""
        if not self.failures:
            return
        seen = [g for g in self.failures.groups() if g["last"] >= self.logged]
        if seen:
            records = [{"timeUnixNano": str(int(g["last"] * 10**9)), "severityNumber": 17, "severityText": "ERROR",
                        "body": {"stringValue": f"{g['integration']} {g['operation']} {g['kind']}"},
                        "attributes": _attrs(integration=g["integration"], operation=g["operation"], kind=g["kind"]) +
                        [{"key": "cloud_agent.failure.count", "value": {"intValue": str(g["count"])}}]} for g in seen]
            body = {"resourceLogs": [{"resource": {"attributes": _attrs(**{"service.name": "cloud-agent"})},
                                      "scopeLogs": [{"scope": {"name": "cloud_agent.failures"}, "logRecords": records}]}]}
            self.send(self.url.replace("/v1/metrics", "/v1/logs"), json.dumps(body).encode(), self.headers)
        self.logged = now

    def payload(self, end, merged):
        start = self.started
        if not merged:
            return None
        points = lambda index, cast: [
            {"attributes": _attrs(integration=k[0], operation=k[1], target=k[2], outcome=k[3], kind=k[4]),
             "startTimeUnixNano": str(start * 10**9), "timeUnixNano": str(end * 10**9), cast: v[index] if cast == "asDouble" else str(v[index])}
            for k, v in sorted(merged.items()) if v[index]]
        metric = lambda name, unit, index, cast: {"name": name, "unit": unit, "sum": {
            "aggregationTemporality": 2, "isMonotonic": True, "dataPoints": points(index, cast)}}
        return {"resourceMetrics": [{
            "resource": {"attributes": _attrs(**{"service.name": "cloud-agent"})},
            "scopeMetrics": [{"scope": {"name": "cloud_agent.insights"}, "metrics": [
                metric("cloud_agent.calls", "{call}", 0, "asInt"),
                metric("cloud_agent.seconds", "s", 1, "asDouble"),
                metric("cloud_agent.amount", "1", 2, "asDouble")]}]}]}

    def _post(self, url, data, headers):
        request = urllib.request.Request(url, data, {"Content-Type": "application/json", **headers})
        with insights.timed("otlp", url.rsplit("/", 1)[-1]), urllib.request.urlopen(request, timeout=10) as response:
            response.read(200)
