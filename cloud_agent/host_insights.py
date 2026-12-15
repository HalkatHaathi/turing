"""The Host's figures for its Admin, read from the Insights store and the list of Teammates.

Only counts and labels are used; a Teammate's login is looked up here from the people list and goes no further than
the reply. Health follows the rules every alert later uses, so that a page and an alert never disagree.
"""
import csv
import io
import time

from . import insights

# counters that are not calls to something outside
OWN = {"model", "task", "signin"}
HEALTH_WINDOW, DOWN_WINDOW = 15 * 60, 5 * 60
DEGRADED_BELOW, MIN_CALLS = 0.95, 5  # success rate, and how many calls are needed before it says anything
DOWN_CALLS = 3  # no success in this many calls within DOWN_WINDOW is down


def _count(rows, **where):
    return sum(r["calls"] for r in rows if all(r[k] == v for k, v in where.items()))


def p95(rows):
    """The upper bound in seconds of the latency bucket that holds the 95th percentile, or None."""
    total = sum(r["calls"] for r in rows)
    seen = 0
    for bucket in sorted({r["bucket"] for r in rows}):
        seen += sum(r["calls"] for r in rows if r["bucket"] == bucket)
        if seen >= total * 0.95:
            return bucket
    return None


def health(store, now):
    """[{name, status, calls, errors}] for each outside thing called in the last 15 minutes: down (no success in the
    last 5 minutes, over at least 3 calls), degraded (success under 95% over at least 5 calls), ok."""
    recent = [r for r in store.read(now - HEALTH_WINDOW, now + 60) if r["integration"] not in OWN]
    out = []
    for name in sorted({r["integration"] for r in recent}):
        mine = [r for r in recent if r["integration"] == name]
        calls, errors = _count(mine), _count(mine, outcome="error")
        latest = store.read(now - DOWN_WINDOW, now + 60, integration=name)
        if _count(latest) >= DOWN_CALLS and _count(latest, outcome="ok") == 0:
            status = "down"
        elif calls >= MIN_CALLS and (calls - errors) / calls < DEGRADED_BELOW:
            status = "degraded"
        else:
            status = "ok"
        out.append({"name": name, "status": status, "calls": calls, "errors": errors})
    return out


def summary(store, people, prices, now, days):
    since = now - days * 86400
    rows = store.read(since, now + 60)
    calls = [r for r in rows if r["integration"] not in OWN]
    integrations = []
    for entry in health(store, now):
        mine = [r for r in calls if r["integration"] == entry["name"]]
        total, errors = _count(mine), _count(mine, outcome="error")
        integrations.append({**entry, "calls": total, "errors": errors, "success_rate": (total - errors) / total if total else None,
                             "p95_seconds": p95(mine), "failures": _kinds(mine)})
    # integrations quiet over the last 15 minutes still belong in the table
    seen = {i["name"] for i in integrations}
    for name in sorted({r["integration"] for r in calls} - seen):
        mine = [r for r in calls if r["integration"] == name]
        total, errors = _count(mine), _count(mine, outcome="error")
        integrations.append({"name": name, "status": "idle", "calls": total, "errors": errors,
                             "success_rate": (total - errors) / total if total else None, "p95_seconds": p95(mine),
                             "failures": _kinds(mine)})

    models, unpriced, spend = [], [], 0.0
    for name in sorted({r["target"] for r in rows if r["integration"] == "model"}):
        used = {k: sum(r["amount"] or 0 for r in rows if r["integration"] == "model" and r["target"] == name
                       and r["operation"] == k) for k in ("input", "output", "cached")}
        cost = prices.cost("", name, used) if prices else None
        spend += cost["usd"] if cost else 0
        if not cost:
            unpriced.append(name)
        models.append({"model": name, **used, "usd": cost and cost["usd"]})
    merged = _count(rows, integration="task", operation="pr", outcome="merged_clean") \
        + _count(rows, integration="task", operation="pr", outcome="merged_edited")
    priced = len(models) > len(unpriced)

    ids = {store.person_id(login): login for login in people.logins()}
    activity = [r for r in rows if r["integration"] == "signin" and r["operation"] == "active"]
    teammates = [{"login": login,
                  "tasks": _count(rows, integration="task", operation="finished", who=who),
                  "merged": _count(rows, integration="task", operation="pr", outcome="merged_clean", who=who)
                  + _count(rows, integration="task", operation="pr", outcome="merged_edited", who=who),
                  "active_hours": _count(activity, who=who)} for who, login in sorted(ids.items(), key=lambda i: i[1])]
    return {
        "days": days, "generated": now,
        "teammates": {"total": len(ids), "active": len({r["who"] for r in activity if r["who"]}), "list": teammates,
                      "sessions": {o: _count(rows, integration="signin", operation="session", outcome=o)
                                   for o in ("started", "ended", "expired")},
                      "failures": _kinds([r for r in rows if r["integration"] == "signin" and r["operation"] == "failure"])},
        "tasks": {"finished": _by(rows, "task", "finished"), "pull_requests": _by(rows, "task", "pr")},
        "cost": {"usd": spend if priced else None, "estimated": True, "models": models, "unpriced": unpriced,
                 "per_merged_pr": spend / merged if priced and merged else None, "merged": merged},
        "integrations": integrations,
    }


def _by(rows, integration, operation):
    out = {}
    for r in rows:
        if r["integration"] == integration and r["operation"] == operation:
            out[r["outcome"]] = out.get(r["outcome"], 0) + r["calls"]
    return out


def _kinds(rows):
    out = {}
    for r in rows:
        if r["outcome"] == "error":
            out[r["kind"] or "other"] = out.get(r["kind"] or "other", 0) + r["calls"]
    return out


def export(store, now, days):
    """The daily rollups as CSV text: one row per day and label set, no Teammate in any of them."""
    safe = lambda v: f"'{v}" if isinstance(v, str) and v and v[0] in "=+-@" else v  # a spreadsheet would run it as a formula
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["day", "integration", "operation", "target", "outcome", "kind", "calls", "seconds", "amount"])
    for day, *labels, calls, seconds, amount in store.daily(now - days * 86400, now + 60):
        writer.writerow([time.strftime("%Y-%m-%d", time.gmtime(day)), *map(safe, labels), calls, round(seconds or 0, 3), amount or 0])
    return out.getvalue()
