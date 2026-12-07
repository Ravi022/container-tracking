"""Where cargo sits still: time at the loading port, at transshipment hubs and at the discharge port.

One stage = the time a box spends at one port before it moves on:
  pol  loading port: first gate-in or loading, until the vessel departs
  hub  transshipment port: arrival or discharge, until it is loaded on (or leaves on) the onward vessel
  pod  discharge port: arrival or discharge, until gate-out
A stage with no end yet is "ongoing", and its days run to now. Only events that have really happened are used (not planned ones).
Boxes are judged one by one; a booking-level event with no container number counts for every box of that booking.
Used by the stuck-cargo alert rules and by the dwell analytics, so both always agree.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import mean
from typing import Dict, List, Optional

from .db import iso, parse, tidy_port

START = {"pol": ("GATE_IN_POL", "LOADED_POL"), "hub": ("ARRIVED_TS", "DISCHARGED_TS"), "pod": ("ARRIVED_POD", "DISCHARGED_POD")}
END = {"pol": ("DEPARTED_POL",), "hub": ("LOADED_TS", "DEPARTED_TS", "ARRIVED_POD", "DISCHARGED_POD"),
       "pod": ("GATE_OUT_POD", "LOADED_TS", "DEPARTED_TS")}     # a box loaded onto another ship has left that port, whatever the line called it
STAGE_NAME = {"pol": "Loading port", "hub": "Transshipment port", "pod": "Discharge port"}


def _groups(events: List[dict]) -> Dict[str, List[dict]]:
    real = sorted((e for e in events if not e.get("planned")), key=lambda e: e["ts"])
    boxes = sorted({e.get("container_no") for e in real if e.get("container_no")})
    if not boxes:
        return {"": real}
    return {n: [e for e in real if e.get("container_no") in (n, "", None)] for n in boxes}


def box_stages(evs: List[dict], now: datetime) -> List[dict]:
    """Stages of one box, in time order. `evs` are its real events, sorted by time."""
    out: List[dict] = []
    sailed = next((e["ts"] for e in evs if e["type"] == "DEPARTED_POL"), None)
    at_pod = next((e["ts"] for e in evs if e["type"] in ("ARRIVED_POD", "DISCHARGED_POD", "GATE_OUT_POD")), None)
    for stage in ("pol", "hub", "pod"):
        i, last = 0, None                      # last = (port, end time) of the stay that just finished
        while i < len(evs):
            e = evs[i]
            if e["type"] not in START[stage] or (stage == "pol" and sailed and e["ts"] > sailed) \
                    or (stage == "hub" and at_pod and e["ts"] >= at_pod):
                i += 1                         # a late "loaded" after the ship sailed, or a "hub" report after the box reached its destination
                continue
            if last and (e.get("location") or "") == last[0] and parse(e["ts"]) and parse(e["ts"]) - last[1] <= timedelta(hours=48):
                i += 1                         # a late report of the same stay (e.g. "loaded" logged after the ship sailed)
                continue
            end = next((x for x in evs[i + 1:] if x["type"] in END[stage]), None)
            end_ts = end["ts"] if end else None
            s, t = parse(e["ts"]), parse(end_ts) if end_ts else None
            if s:
                out.append({"stage": stage, "port": tidy_port(e.get("location")) or "", "locode": e.get("locode") or "",
                            "start": e["ts"], "end": end_ts, "ongoing": t is None,
                            "days": round(((t or now) - s).total_seconds() / 86400, 2)})
            # skip the other start events of this same stay
            while i < len(evs) and (evs[i]["ts"] <= (end_ts or "9999") and evs[i]["type"] in START[stage]):
                i += 1
            if end is None:
                break
            last = (e.get("location") or "", t)
    out.sort(key=lambda x: x["start"])
    return out


def booking_stages(events: List[dict], now: datetime) -> List[dict]:
    """Stages of a booking: per port and stage the slowest box, with how many boxes took part."""
    best: Dict[tuple, dict] = {}
    count: Dict[tuple, set] = defaultdict(set)
    for box, evs in _groups(events).items():
        for s in box_stages(evs, now):
            key = (s["stage"], s["port"], s["start"][:10])
            count[key].add(box)
            if key not in best or s["days"] > best[key]["days"]:
                best[key] = s
    res = []
    for key, s in best.items():
        res.append(dict(s, boxes=len(count[key])))
    return sorted(res, key=lambda x: x["start"])


def waiting_now(events: List[dict], now: datetime, stage: str) -> Optional[dict]:
    """The longest ongoing stay of `stage` among the booking's boxes right now, or None."""
    worst = None
    for s in booking_stages(events, now):
        if s["stage"] == stage and s["ongoing"] and (worst is None or s["days"] > worst["days"]):
            worst = s
    return worst


def compute(conn, now: datetime, th: Optional[dict] = None) -> Dict:
    """Dwell analytics across all bookings."""
    from .rules import DEFAULTS
    t = dict(DEFAULTS)
    t.update(th or {})
    limits = {"pol": t["pol_wait_warn"], "hub": t["hub_wait_warn"], "pod": t["pod_wait_warn"]}
    rows: List[dict] = []
    for b in conn.execute("SELECT * FROM bookings"):
        b = dict(b)
        evs = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
        for s in booking_stages(evs, now):
            rows.append(dict(s, booking_id=b["id"], booking_no=b["booking_no"], liner=b["liner"] or "Unknown", pol=b["pol"], pod=b["pod"],
                             closed=bool(b["closed"]), over=s["days"] >= limits[s["stage"]]))
    by_port: Dict[tuple, List[dict]] = defaultdict(list)
    by_line: Dict[tuple, List[dict]] = defaultdict(list)
    for r in rows:
        by_port[(r["stage"], r["port"])].append(r)
        by_line[(r["liner"], r["stage"])].append(r)

    def agg(rs):
        done = [x["days"] for x in rs if not x["ongoing"]]
        allv = [x["days"] for x in rs]
        return {"visits": len(rs), "finished": len(done), "ongoing": sum(1 for x in rs if x["ongoing"]),
                "avg_days": round(mean(done), 1) if done else None, "longest_days": round(max(allv), 1) if allv else None,
                "over_limit": sum(1 for x in rs if x["over"])}

    ports = sorted(({"stage": k[0], "stage_name": STAGE_NAME[k[0]], "port": k[1], "limit_days": limits[k[0]], **agg(v)} for k, v in by_port.items()),
                   key=lambda x: (-(x["longest_days"] or 0)))
    lines = sorted(({"liner": k[0], "stage": k[1], "stage_name": STAGE_NAME[k[1]], **agg(v)} for k, v in by_line.items()),
                   key=lambda x: (x["liner"], x["stage"]))
    now_list = sorted((r for r in rows if r["ongoing"] and not r["closed"]), key=lambda x: -x["days"])
    return {"generated": iso(now), "limits": limits, "waiting_now": now_list, "by_port": ports, "by_line": lines,
            "stages": sorted(rows, key=lambda x: (x["booking_no"], x["start"])),
            "note": "Days are counted from the line's reported events. An ongoing stay is counted up to now."}
