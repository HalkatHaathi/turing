"""The OTLP export: off unless set, whole minutes once each, and only what the store holds."""
import json
import tempfile
import unittest
from pathlib import Path

from cloud_agent.insights import Insights
from cloud_agent.otlp import Exporter

T = 1_700_000_040.0  # on a minute


class Clock:
    now = T

    def __call__(self):
        return self.now


class ExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.clock, self.sent = Clock(), []
        self.store = Insights(clock=self.clock)
        self.out = Exporter(self.store, "https://otel.test/", {"api-key": "k"}, 60, self.clock, lambda *a: self.sent.append(a))

    def points(self, body, name):
        [metric] = [m for m in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"] if m["name"] == name]
        return metric["sum"]["dataPoints"]

    def test_whole_minutes_are_sent_once_as_deltas_without_the_teammate(self):
        self.store.record("github", "api_get", 0.5, who="p1")
        self.store.record("github", "api_get", 1.5, who="p2")
        self.store.record("github", "api_get", 0.1, "error", "http_403")
        self.clock.now += 60
        self.out.tick()
        [(url, data, headers)] = self.sent
        self.assertEqual((url, headers), ("https://otel.test/v1/metrics", {"api-key": "k"}))
        body = json.loads(data)
        calls = {tuple(a["value"]["stringValue"] for a in p["attributes"]): p["asInt"] for p in self.points(body, "cloud_agent.calls")}
        self.assertEqual(calls, {("github", "api_get", "ok"): "2", ("github", "api_get", "error", "http_403"): "1"})
        self.assertNotIn("p1", data.decode())
        self.assertEqual(self.points(body, "cloud_agent.calls")[0]["startTimeUnixNano"], str(int(T) * 10**9))
        self.store.record("github", "api_get", 0.5)
        self.clock.now += 60
        self.out.tick()
        again = {tuple(a["value"]["stringValue"] for a in p["attributes"]): p["asInt"] for p in self.points(json.loads(self.sent[1][1]), "cloud_agent.calls")}
        self.assertEqual(again[("github", "api_get", "ok")], "3")  # running totals, and the quiet series is still there
        self.assertEqual(again[("github", "api_get", "error", "http_403")], "1")

    def test_the_interval_holds_and_a_failed_send_is_sent_again(self):
        self.store.record("qdrant", "post", 0.2)
        self.clock.now += 60
        self.out.send = lambda *a: (_ for _ in ()).throw(OSError("away"))
        with self.assertRaises(OSError):
            self.out.tick()
        self.out.send = lambda *a: self.sent.append(a)
        self.clock.now += 60
        self.out.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.points(json.loads(self.sent[0][1]), "cloud_agent.calls")[0]["asInt"], "1")

    def test_failures_go_as_logs_with_what_and_how_but_never_the_message(self):
        from cloud_agent.failures import FailureLog
        log = FailureLog(self.dir / "db", self.store, lambda login, text: "Bad credentials for the key", clock=self.clock, sync=True)
        self.out.failures = log
        log.record("github", "api_get", "http_401", "Bad credentials", "ada")
        self.clock.now += 60
        self.out.tick()
        [(url, data, _)] = [s for s in self.sent if s[0].endswith("/v1/logs")]
        self.assertEqual(url, "https://otel.test/v1/logs")
        [record] = json.loads(data)["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
        self.assertEqual((record["body"]["stringValue"], record["severityText"]), ("github api_get http_401", "ERROR"))
        self.assertNotIn("credentials", data.decode().lower())
        self.assertNotIn("ada", data.decode())
        self.clock.now += 60
        self.out.tick()
        self.assertEqual(len([s for s in self.sent if s[0].endswith("/v1/logs")]), 1)  # nothing new since

    def test_only_an_http_address_is_taken(self):
        for bad in ("file:///etc/passwd", "collector:4318", ""):
            with self.assertRaises(ValueError):
                Exporter(self.store, bad)


if __name__ == "__main__":
    unittest.main()
