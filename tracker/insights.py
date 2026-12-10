"""Management views worked out from the database: delay tracker, carrier reliability, arrival calendar, one-page summary.

Only what the vendors reported is used: ETAs come from eta_history (one row each time the ETA changed), arrivals from events.
"""
from __future__ import annotations

import calendar as _cal
from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
from typing import Dict, List, Optional

from .db import parse, tidy_port
from .providers.base import ARRIVED_TS, DISCHARGED_TS

ARRIVED_STATES = ("Arrived", "At POD", "Delivered")


def _d(a, b) -> Optional[float]:
    a, b = parse(a), parse(b)
    return round((a - b).total_seconds() / 86400, 1) if a and b else None


def delays(conn, now: datetime, min_days: float = 0.0) -> List[Dict]:
    """Every shipment whose ETA at the destination moved: first ETA seen, current ETA, days moved, and each change in between."""
    out = []
    for b in conn.execute("SELECT * FROM bookings WHERE closed=0 ORDER BY booking_no"):
        hist = [dict(r) for r in conn.execute("SELECT seen_at, eta_pod FROM eta_history WHERE booking_id=? AND eta_pod IS NOT NULL ORDER BY seen_at", (b["id"],))]
        first = b["eta_pod_original"] or (hist[0]["eta_pod"] if hist else None)
        moved = _d(b["eta_pod"], first)
        if moved is None or abs(moved) < min_days:
            continue
        steps, prev = [], first
        for h in hist:
            if h["eta_pod"] != prev:
                steps.append({"seen_at": h["seen_at"], "eta": h["eta_pod"], "change_days": _d(h["eta_pod"], prev)})
                prev = h["eta_pod"]
        if not steps and not moved:
            continue                                 # the ETA never moved: not a delay
        out.append({"id": b["id"], "booking_no": b["booking_no"], "liner": b["liner"], "pol": b["pol"], "pod": b["pod"],
                    "containers": (b["n_containers"] if b["n_containers"] is not None else 1), "status": b["status"], "first_eta": first, "eta": b["eta_pod"],
                    "moved_days": moved, "changes": len(steps), "history": steps,
                    "points": ([{"t": first, "eta": first}] if first else []) + [{"t": s["seen_at"], "eta": s["eta"]} for s in steps]})
    return sorted(out, key=lambda x: -x["moved_days"])


def reliability(conn, now: datetime, late_days: float = 2.0) -> List[Dict]:
    """Per shipping line: how often the ETA held, how far it moved, how many rollovers. Based on every shipment we track."""
    by: Dict[str, Dict] = defaultdict(lambda: {"shipments": 0, "arrived": 0, "on_time": 0, "late": 0, "slips": [], "rollovers": 0, "transit": []})
    rolled = {r[0] for r in conn.execute("SELECT DISTINCT booking_id FROM events WHERE type='ROLLED' AND planned=0")}
    for b in conn.execute("SELECT * FROM bookings"):
        L = by[b["liner"] or "Unknown"]
        L["shipments"] += 1
        L["rollovers"] += b["id"] in rolled
        slip = _d(b["eta_pod"], b["eta_pod_original"])
        if slip is not None:
            L["slips"].append(slip)
            if slip >= late_days:
                L["late"] += 1
            else:
                L["on_time"] += 1
        if (b["status"] in ARRIVED_STATES) or b["closed"]:
            L["arrived"] += 1
        t = _d(b["eta_pod"], b["etd_pol"])
        if t and t > 0:
            L["transit"].append(t)
    rows = []
    for k, v in by.items():
        judged = v["on_time"] + v["late"]
        rows.append({"liner": k, "shipments": v["shipments"], "arrived": v["arrived"], "judged": judged,
                     "on_time_pct": round(100 * v["on_time"] / judged) if judged else None,
                     "avg_slip_days": round(sum(v["slips"]) / len(v["slips"]), 1) if v["slips"] else None,
                     "worst_slip_days": max(v["slips"]) if v["slips"] else None,
                     "rollovers": v["rollovers"],
                     "avg_transit_days": round(sum(v["transit"]) / len(v["transit"]), 1) if v["transit"] else None})
    return sorted(rows, key=lambda r: (r["on_time_pct"] is None, -(r["on_time_pct"] or 0), -r["shipments"]))


def calendar(conn, month: str, now: datetime) -> Dict:
    """Expected arrivals (line ETA) for one month, grouped by day. month is 'YYYY-MM'."""
    try:
        y, m = (int(x) for x in month.split("-"))
        first = datetime(y, m, 1)
    except (ValueError, AttributeError):
        first = datetime(now.year, now.month, 1)
        y, m = first.year, first.month
    last = _cal.monthrange(y, m)[1]
    days: Dict[str, List[Dict]] = defaultdict(list)
    for b in conn.execute("SELECT id, booking_no, liner, pol, pod, vessel, status, n_containers, eta_pod, closed FROM bookings WHERE eta_pod IS NOT NULL"):
        e = parse(b["eta_pod"])
        if e and e.year == y and e.month == m:
            days[e.strftime("%Y-%m-%d")].append({"id": b["id"], "booking_no": b["booking_no"], "liner": b["liner"], "pol": b["pol"], "pod": b["pod"], "vessel": b["vessel"],
                                                 "status": b["status"], "containers": (b["n_containers"] if b["n_containers"] is not None else 1), "arrived": b["status"] in ARRIVED_STATES or bool(b["closed"])})
    return {"month": "%04d-%02d" % (y, m), "first_weekday": first.weekday(), "days_in_month": last, "today": now.strftime("%Y-%m-%d"),
            "days": days, "total_shipments": sum(len(v) for v in days.values()), "total_containers": sum(x["containers"] for v in days.values() for x in v)}


SUSPECT_HUB_DAYS = 30        # a "wait" this long is more likely a missing departure report than a real wait


def at_transshipment(conn, now: datetime, th: Dict = None) -> List[Dict]:
    """Shipments whose cargo is waiting at a transshipment port now, longest wait first.
    flag: ok (under the warning limit), warn, crit, or check (so long that the line probably never reported the departure)."""
    from .dwell import booking_stages
    from .rules import DEFAULTS
    t = dict(DEFAULTS, **(th or {}))
    out = []
    for b in conn.execute("SELECT * FROM bookings WHERE closed=0 AND status='Transshipment'"):   # same definition as the status tiles
        evs = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
        stay = [s for s in booking_stages(evs, now) if s["stage"] == "hub" and s["ongoing"]]
        hub, since, moved_on = None, None, False
        if stay:
            s = max(stay, key=lambda x: x["days"])
            hub, since = s["port"], s["start"]
        else:                                                      # no open stay: use the latest hub event the line reported
            last = [e for e in evs if not e["planned"] and e["type"] in ("ARRIVED_TS", "DISCHARGED_TS", "LOADED_TS", "DEPARTED_TS")]
            if last:
                e = max(last, key=lambda x: x["ts"])
                hub, since = tidy_port(e["location"]), e["ts"]
                moved_on = e["type"] in ("LOADED_TS", "DEPARTED_TS")      # already on the onward vessel: not waiting
            else:
                hub = b["hub"]
        days = round((now - parse(since)).total_seconds() / 86400, 1) if since and parse(since) and not moved_on else None
        flag = ("onward" if moved_on else "unknown" if days is None else "check" if days >= SUSPECT_HUB_DAYS else "crit" if days >= t["hub_wait_crit"]
                else "warn" if days >= t["hub_wait_warn"] else "ok")
        eta = parse(b["eta_pod"])
        out.append({"id": b["id"], "booking_no": b["booking_no"], "liner": b["liner"], "pol": b["pol"], "hub": hub or "not reported", "pod": b["pod"],
                    "vessel": b["vessel"], "containers": (b["n_containers"] if b["n_containers"] is not None else 1), "since": since, "days": days, "eta": b["eta_pod"],
                    "eta_passed": bool(eta and eta < now), "flag": flag, "moved_on": moved_on})
    return sorted(out, key=lambda x: -(x["days"] if x["days"] is not None else -1))


def summary(conn, now: datetime, th: Dict = None) -> Dict:
    """Everything the one-page CEO summary shows."""
    open_b = [dict(r) for r in conn.execute("SELECT * FROM bookings WHERE closed=0")]
    status: Dict[str, Dict] = defaultdict(lambda: {"shipments": 0, "containers": 0})
    for b in open_b:
        s = status[b["status"] or "Not started"]
        s["shipments"] += 1
        s["containers"] += (b["n_containers"] if b["n_containers"] is not None else 1)
    urgent = [dict(r) for r in conn.execute(
        "SELECT a.id, a.severity, a.title, a.detail, a.action, a.created_at, a.rule, b.booking_no, b.pol, b.pod, b.liner, b.n_containers containers FROM alerts a"
        " JOIN bookings b ON b.id=a.booking_id WHERE a.status IN ('new','sent') AND a.rule NOT IN ('arrival')"
        " ORDER BY CASE a.severity WHEN 'crit' THEN 0 ELSE 1 END, a.created_at LIMIT 5")]
    crit = conn.execute("SELECT COUNT(*) FROM alerts WHERE status IN ('new','sent') AND severity='crit'").fetchone()[0]
    warn = conn.execute("SELECT COUNT(*) FROM alerts WHERE status IN ('new','sent') AND severity='warn'").fetchone()[0]
    soon = []
    for b in open_b:
        e = parse(b["eta_pod"])
        if e and now - timedelta(days=1) <= e <= now + timedelta(days=14) and b["status"] not in ARRIVED_STATES:
            soon.append({"booking_no": b["booking_no"], "pol": b["pol"], "pod": b["pod"], "liner": b["liner"], "vessel": b["vessel"], "eta": b["eta_pod"],
                         "containers": (b["n_containers"] if b["n_containers"] is not None else 1), "days": round((e - now).total_seconds() / 86400, 1)})
    soon.sort(key=lambda x: x["eta"])
    late = [d for d in delays(conn, now, 2) if d["moved_days"] > 0][:5]     # later than first promised only; earlier is not a delay
    return {"generated_at": now.strftime("%Y-%m-%d %H:%M"), "shipments": len(open_b), "containers": sum((b["n_containers"] if b["n_containers"] is not None else 1) for b in open_b),
            "by_status": sorted(({"status": k, **v} for k, v in status.items()), key=lambda x: -x["containers"]),
            "critical": crit, "warnings": warn, "urgent": urgent, "arrivals": soon[:8], "arrivals_14d_containers": sum(x["containers"] for x in soon),
            "transshipment": at_transshipment(conn, now, th),
            "hub_limits": [({**__import__("tracker.rules", fromlist=["x"]).DEFAULTS, **(th or {})})[k] for k in ("hub_wait_warn", "hub_wait_crit")],
            "congestion": __import__("tracker.congestion", fromlist=["x"]).congested(conn, now),
            "delays": [{k: d[k] for k in ("booking_no", "pol", "pod", "liner", "first_eta", "eta", "moved_days")} for d in late]}


def summary_cached(conn, now: datetime, db_path: str, th: Dict = None, hours: float = 6, fresh: bool = False) -> Dict:
    """The one-page summary, rebuilt at most every `hours` (a snapshot kept next to the database), so the page stays the same between updates."""
    import json, os
    p = os.path.join(os.path.dirname(os.path.abspath(db_path)), "summary_snapshot.json")
    snap = None
    if not fresh:
        try:
            with open(p, encoding="utf-8") as f:
                snap = json.load(f)
            built = parse(snap.get("built_at"))
            if built is None or now - built >= timedelta(hours=hours) or built > now:
                snap = None
        except (OSError, ValueError):
            snap = None
    if snap is None:
        snap = dict(summary(conn, now, th), built_at=now.strftime("%Y-%m-%dT%H:%M:%S"))
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snap, f)
        os.replace(tmp, p)
    built = parse(snap["built_at"])
    snap["next_update"] = (built + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")
    snap["update_hours"] = hours
    return snap


def summary_email(conn, now: datetime):
    """(subject, text, html) for the morning mail to the CEO."""
    s = summary(conn, now)
    subject = "Container summary %s: %d containers on the way, %d critical" % (now.strftime("%d %b"), s["containers"], s["critical"])
    box = lambda n, label: ("<td style='padding:10px 14px;border:1px solid #e3e7ee;text-align:center'><div style='font-size:22px;font-weight:700'>%s</div>"
                            "<div style='font-size:12px;color:#5a6678'>%s</div></td>" % (n, escape(label)))
    tiles = box(s["shipments"], "shipments") + box(s["containers"], "containers") + box(s["critical"], "critical alerts") + box(s["arrivals_14d_containers"], "containers due in 14 days")
    status = "".join("<tr><td style='padding:4px 10px'>%s</td><td style='padding:4px 10px;text-align:right'>%d shipments &middot; %d containers</td></tr>" % (escape(r["status"]), r["shipments"], r["containers"]) for r in s["by_status"])
    urgent = "".join("<li style='margin-bottom:8px'><b>%s</b> %s<br><span style='color:#5a6678'>%s to %s &middot; %s</span><br><span style='color:#1f4fd8'>Next: %s</span></li>" % (
        escape(u["booking_no"]), escape(u["title"]), escape(u["pol"] or "?"), escape(u["pod"] or "?"), escape(u["liner"] or ""), escape(u["action"] or "")) for u in s["urgent"]) or "<li>No open problems.</li>"
    arr = "".join("<tr><td style='padding:4px 10px'>%s</td><td style='padding:4px 10px'>%s</td><td style='padding:4px 10px'>%s</td><td style='padding:4px 10px;text-align:right'>%d</td></tr>" % (
        escape(a["eta"][:10]), escape(a["booking_no"]), escape(a["pod"] or ""), a["containers"]) for a in s["arrivals"]) or "<tr><td style='padding:4px 10px'>None in the next 14 days</td></tr>"
    flag_txt = {"check": "Check data", "crit": "Critical", "warn": "Warning", "ok": "Normal", "unknown": "No hub date", "onward": "On onward vessel"}
    flag_col = {"check": "#bd7300", "crit": "#cc2d43", "warn": "#bd7300", "ok": "#14885a", "unknown": "#5a6678", "onward": "#1f4fd8"}
    cell = "padding:4px 8px;border-bottom:1px solid #e3e7ee"
    ts_rows = "".join(
        "<tr><td style='%s'>%s</td><td style='%s'>%s</td><td style='%s'>%s</td><td style='%s;text-align:right'>%d</td><td style='%s'>%s</td><td style='%s;color:%s;font-weight:600'>%s</td></tr>" % (
            cell, escape(t["booking_no"]), cell, escape(t["hub"]), cell, escape(t["pod"] or ""), cell, t["containers"], cell,
            "left the hub" if t["moved_on"] else ("%s days" % t["days"] if t["days"] is not None else "n/a"), cell, flag_col[t["flag"]], flag_txt[t["flag"]])
        for t in s["transshipment"]) or "<tr><td style='padding:4px 8px'>No cargo is waiting at a transshipment port.</td></tr>"
    ts_html = ("<h3>Cargo at a transshipment port right now (%d shipments, %d containers)</h3>"
               "<table style='border-collapse:collapse;width:100%%;font-size:13px'><tr style='color:#5a6678'><td style='padding:4px 8px'>Booking</td><td style='padding:4px 8px'>Waiting at</td>"
               "<td style='padding:4px 8px'>Final port</td><td style='padding:4px 8px;text-align:right'>Boxes</td><td style='padding:4px 8px'>Waiting</td><td style='padding:4px 8px'>Flag</td></tr>%s</table>"
               "<p style='color:#8a94a6;font-size:12px'>\"Check data\" means the wait is so long that the line probably never reported the departure.</p>") % (
        len(s["transshipment"]), sum(t["containers"] for t in s["transshipment"]), ts_rows)
    html = ("<div style='font-family:Segoe UI,Arial,sans-serif;max-width:720px;color:#0f1a2b'><h2 style='margin:0 0 4px'>Container summary</h2>"
            "<p style='color:#5a6678;margin:0 0 14px'>%s</p><table style='border-collapse:collapse;margin-bottom:16px'><tr>%s</tr></table>"
            "<h3>Where everything is</h3><table style='border-collapse:collapse;width:100%%'>%s</table>"
            "%s<h3>Top problems</h3><ol style='padding-left:20px'>%s</ol><h3>Next arrivals</h3>"
            "<table style='border-collapse:collapse;width:100%%'><tr style='color:#5a6678'><td style='padding:4px 10px'>ETA</td><td style='padding:4px 10px'>Booking</td><td style='padding:4px 10px'>Port</td><td style='padding:4px 10px;text-align:right'>Containers</td></tr>%s</table>"
            "<p style='color:#8a94a6;font-size:12px;margin-top:16px'>Sent by the container tracking system.</p></div>") % (
        now.strftime("%A %d %B %Y"), tiles, status, ts_html, urgent, arr)
    text = "%s\n\n%d shipments, %d containers, %d critical alerts.\n\nAt a transshipment port now:\n%s\n\nTop problems:\n%s\n\nNext arrivals:\n%s" % (
        subject, s["shipments"], s["containers"], s["critical"],
        "\n".join("- %s at %s to %s: %s (%s)" % (t["booking_no"], t["hub"], t["pod"] or "?", "left the hub" if t["moved_on"] else ("%s days" % t["days"] if t["days"] is not None else "n/a"), flag_txt[t["flag"]]) for t in s["transshipment"]) or "- none",
        "\n".join("- %s: %s (next: %s)" % (u["booking_no"], u["title"], u["action"] or "") for u in s["urgent"]) or "- none",
        "\n".join("- %s %s %s (%d containers)" % (a["eta"][:10], a["booking_no"], a["pod"] or "", a["containers"]) for a in s["arrivals"]) or "- none")
    return subject, text, html
