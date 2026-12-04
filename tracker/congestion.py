"""Port congestion, judged from our own shipments only (no outside data):

  * waiting boxes   cargo that arrived at the port and still has not gated out, or recent boxes that waited a long time
  * ships at anchor our tracked ships lying at anchor or nearly stopped close to the port (AIS)

A port is "congested" when either signal passes its limit. The alert rule warns about every shipment due there soon.
Limits: thresholds congestion_wait_days, congestion_ships, congestion_radius_nm, congestion_notice_days.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List

from .db import parse
from .dwell import booking_stages

LIMITS = {"congestion_wait_days": 4, "congestion_ships": 2, "congestion_radius_nm": 40, "congestion_notice_days": 10}


def _nm(a, b) -> float:
    from .rules import _nm as nm
    return nm(a, b)


def compute(conn, now: datetime, th: Dict = None) -> Dict[str, Dict]:
    """{port key: {port, congested, reasons, waiting_boxes, avg_wait_days, anchored_ships}} for every discharge port we know."""
    t = dict(LIMITS, **{k: v for k, v in (th or {}).items() if k in LIMITS})
    waits: Dict[str, List[float]] = defaultdict(list)
    ongoing: Dict[str, int] = defaultdict(int)
    names: Dict[str, str] = {}
    coords: Dict[str, tuple] = {}
    bookings = [dict(r) for r in conn.execute("SELECT * FROM bookings")]
    for b in bookings:
        key = b["pod_locode"] or b["pod"]
        if not key:
            continue
        names[key] = b["pod"] or key
        if b["pod_locode"] and key not in coords:
            p = conn.execute("SELECT lat, lon FROM ports WHERE locode=? AND lat IS NOT NULL", (b["pod_locode"],)).fetchone()
            if p:
                coords[key] = (p["lat"], p["lon"])
        evs = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
        for s in booking_stages(evs, now):
            if s["stage"] != "pod":
                continue
            if s["ongoing"]:
                ongoing[key] += s["boxes"]
                waits[key].append(s["days"])
            elif parse(s["end"]) and now - parse(s["end"]) <= timedelta(days=45):
                waits[key].append(s["days"])
    anchored: Dict[str, set] = defaultdict(set)
    for v in conn.execute("SELECT name, lat, lon, navstat, speed_knots, position_ts FROM vessels WHERE lat IS NOT NULL AND position_ts IS NOT NULL"):
        seen = parse(v["position_ts"])
        if not seen or now - seen > timedelta(hours=24):
            continue
        if not (v["navstat"] == 1 or (v["speed_knots"] is not None and v["speed_knots"] < 1 and v["navstat"] != 5)):
            continue
        for key, xy in coords.items():
            if _nm((v["lat"], v["lon"]), xy) <= t["congestion_radius_nm"]:
                anchored[key].add(v["name"])
    out: Dict[str, Dict] = {}
    for key in names:
        ws = waits.get(key) or []
        avg = round(sum(ws) / len(ws), 1) if ws else None
        reasons = []
        if avg is not None and avg >= t["congestion_wait_days"] and len(ws) >= 2:
            reasons.append("cargo waits %.1f days on average before pickup (%d recent boxes or bookings)" % (avg, len(ws)))
        if len(anchored.get(key, ())) >= t["congestion_ships"]:
            reasons.append("%d of our ships are waiting at anchor nearby: %s" % (len(anchored[key]), ", ".join(sorted(anchored[key]))))
        out[key] = {"port": names[key], "congested": bool(reasons), "reasons": reasons, "waiting_boxes": ongoing.get(key, 0),
                    "avg_wait_days": avg, "anchored_ships": sorted(anchored.get(key, ()))}
    return out


def congested(conn, now: datetime, th: Dict = None) -> List[Dict]:
    return sorted((v for v in compute(conn, now, th).values() if v["congested"]), key=lambda v: -(v["avg_wait_days"] or 0))
