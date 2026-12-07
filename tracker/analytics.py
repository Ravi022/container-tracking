"""Numbers for the Analytics page. Computed from what is in the database, nothing invented."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean
from typing import Dict, List

from .db import parse, tidy_port
from .providers.base import ARRIVED_TS, DEPARTED_TS, DISCHARGED_TS


def _days(a, b):
    a, b = parse(a), parse(b)
    return (a - b).total_seconds() / 86400 if a and b else None


def compute(conn, now: datetime) -> Dict:
    bookings = [dict(r) for r in conn.execute("SELECT * FROM bookings")]
    by_line: Dict[str, Dict] = defaultdict(lambda: {"bookings": 0, "containers": 0, "transit": [], "slip": [], "delayed": 0})
    by_pod: Dict[str, Dict] = defaultdict(lambda: {"bookings": 0, "containers": 0})
    status: Dict[str, int] = defaultdict(int)
    weeks: Dict[str, int] = defaultdict(int)
    slip_buckets = {"On plan": 0, "Late 2-4 days": 0, "Late 5+ days": 0, "Early": 0}
    for b in bookings:
        n = (b["n_containers"] if b["n_containers"] is not None else 1)
        L = by_line[b["liner"] or "Unknown"]
        L["bookings"] += 1
        L["containers"] += n
        t = _days(b["eta_pod"], b["etd_pol"])
        if t is not None and t > 0:
            L["transit"].append(t)
        s = _days(b["eta_pod"], b["eta_pod_original"])
        if s is not None:
            L["slip"].append(s)
            L["delayed"] += s >= 2
            slip_buckets["Early" if s <= -1 else "On plan" if s < 2 else "Late 2-4 days" if s < 5 else "Late 5+ days"] += 1
        P = by_pod[b["pod"] or "Unknown"]
        P["bookings"] += 1
        P["containers"] += n
        status[b["status"] or "Not started"] += 1
        eta = parse(b["eta_pod"])
        if eta and eta >= now - timedelta(days=1) and not b["closed"]:
            monday = (eta - timedelta(days=eta.weekday())).date().isoformat()
            weeks[monday] += n
    lines = [{"liner": k, "bookings": v["bookings"], "containers": v["containers"],
              "avg_transit_days": round(mean(v["transit"]), 1) if v["transit"] else None,
              "avg_slip_days": round(mean(v["slip"]), 1) if v["slip"] else None, "delayed_bookings": v["delayed"]}
             for k, v in by_line.items()]
    # time spent at transshipment ports: arrival to departure, per container
    dwell: Dict[str, List[float]] = defaultdict(list)
    ev = defaultdict(list)
    for e in conn.execute("SELECT booking_id, container_no, type, location, ts FROM events WHERE planned=0 ORDER BY ts"):
        e = dict(e, location=tidy_port(e["location"]))
        ev[(e["booking_id"], e["container_no"])].append(e)
    for evs in ev.values():
        arrived = {}
        for e in evs:
            if e["type"] in (ARRIVED_TS, DISCHARGED_TS):
                arrived.setdefault(e["location"], e["ts"])
            elif e["type"] == DEPARTED_TS and e["location"] in arrived:
                d = _days(e["ts"], arrived.pop(e["location"]))
                if d is not None:
                    dwell[e["location"]].append(d)
    rules = [dict(r) for r in conn.execute(
        "SELECT rule, COUNT(*) total, SUM(status IN ('new','sent')) open FROM alerts GROUP BY rule ORDER BY total DESC")]
    return {"by_line": sorted(lines, key=lambda x: -x["containers"]),
            "by_pod": sorted(({"pod": k, **v} for k, v in by_pod.items()), key=lambda x: -x["containers"]),
            "status": [{"status": k, "bookings": v} for k, v in sorted(status.items(), key=lambda x: -x[1])],
            "arrivals_by_week": [{"week": k, "containers": v} for k, v in sorted(weeks.items())],
            "eta_vs_original": [{"bucket": k, "bookings": v} for k, v in slip_buckets.items()],
            "hub_dwell": sorted(({"hub": k, "visits": len(v), "avg_days": round(mean(v), 1), "max_days": round(max(v), 1)} for k, v in dwell.items()),
                                key=lambda x: -x["avg_days"]),
            "alerts_by_rule": rules,
            "totals": {"bookings": len(bookings), "containers": sum((b["n_containers"] if b["n_containers"] is not None else 1) for b in bookings)}}
