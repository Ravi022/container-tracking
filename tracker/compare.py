"""Who predicts arrival better: the shipping line (via Terminal49) or the ship itself (via AIS)?

For every open booking we line up
  * the line's ETA at the discharge port and every change of it (eta_history), and
  * the ship's ETA from each position we stored (the crew's entry, and the vendor's own prediction when present).
A ship's ETA is only comparable while the ship is bound for OUR discharge port. Crews often leave an old destination in
place, so a stale destination is reported as "not comparable" rather than shown as a difference.

When the ship actually arrives (an arrival event that is not planned) every earlier estimate is scored against that real time,
so after a few shipments you have a measured answer, not an opinion.
"""
from datetime import datetime
from typing import Dict, List, Optional

from .db import iso, parse


def _days(a: Optional[datetime], b: Optional[datetime]) -> Optional[float]:
    return None if a is None or b is None else round((a - b).total_seconds() / 86400, 2)


def bound_for(b: dict, p: dict) -> bool:
    dest = ((p.get("destination") or "") + " " + (p.get("dest_locode") or "")).upper().replace(" ", "")
    return bool(b.get("pod_locode") and b["pod_locode"].upper() in dest)


def _ship_eta(p: dict) -> Optional[datetime]:
    return parse(p.get("eta_predicted")) or parse(p.get("eta_ais"))


def _line_eta_at(history: List[dict], current: Optional[str], when: datetime) -> Optional[datetime]:
    """The line's ETA as it stood at `when` (the last change seen before it, else the current value)."""
    seen = [h for h in history if h["eta_pod"] and parse(h["seen_at"]) and parse(h["seen_at"]) <= when]
    return parse(seen[-1]["eta_pod"]) if seen else (parse(history[0]["eta_pod"]) if history else parse(current))


def compute(conn, now: Optional[datetime] = None) -> Dict:
    now = now or datetime.now()
    rows: List[Dict] = []
    # vessel-only shipments have no line ETA to compare
    for b in conn.execute("SELECT * FROM bookings WHERE COALESCE(scac,'')!='VSSL' ORDER BY closed, eta_pod").fetchall():
        b = dict(b)
        v = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                         (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
        if not v:
            continue
        pos = [dict(r) for r in conn.execute("SELECT * FROM vessel_positions WHERE imo=? ORDER BY ts", (v["imo"],))]
        hist = [dict(r) for r in conn.execute("SELECT * FROM eta_history WHERE booking_id=? ORDER BY seen_at", (b["id"],))]
        actual = conn.execute("SELECT MIN(ts) t FROM events WHERE booking_id=? AND planned=0 AND type IN ('ARRIVED_POD','DISCHARGED_POD')",
                              (b["id"],)).fetchone()["t"]
        actual_dt = parse(actual)
        line_now = parse(b["eta_pod"])
        series = []
        for p in pos:
            when = parse(p["ts"])
            eta = _ship_eta(p)
            comparable = bound_for(b, p) and eta is not None
            line_then = _line_eta_at(hist, b["eta_pod"], when)
            stale = bool(eta and when and eta < when and not actual_dt)       # an ETA already in the past at the time of the fix
            series.append({"ts": p["ts"], "src": p["src"], "destination": p["destination"], "ship_eta": iso(eta),
                           "ship_eta_kind": "predicted" if p.get("eta_predicted") else "crew" if p.get("eta_ais") else None,
                           "bound_for_pod": bound_for(b, p), "comparable": comparable and not stale, "stale": stale,
                           "line_eta": iso(line_then), "drift_days": _days(eta, line_then) if comparable and not stale else None,
                           "ship_error_days": _days(eta, actual_dt) if comparable and actual_dt else None,
                           "line_error_days": _days(line_then, actual_dt) if actual_dt else None})
        last = series[-1] if series else None
        if not v["position_ts"] or not last:
            verdict, kind = "No ship position yet, so nothing to compare.", "none"
        elif actual_dt:
            kind, verdict = "arrived", "Arrived %s." % actual_dt.strftime("%d %b %H:%M")
        elif last["stale"]:
            kind, verdict = "stale", "The ship's ETA (%s) is already in the past; the crew has not updated it." % parse(last["ship_eta"]).strftime("%d %b")
        elif not last["bound_for_pod"] and v["last_port_locode"] and (v["dest_locode"] or "")[:5] == v["last_port_locode"][:5]:
            kind = "stale"
            verdict = "The ship's destination still shows %s, the port it already left%s. The crew has not updated it, so its ETA cannot be used." % (
                v["last_port"] or v["last_port_locode"], " on " + parse(v["last_departed"]).strftime("%d %b") if parse(v["last_departed"]) else "")
        elif not last["bound_for_pod"]:
            kind = "elsewhere"
            verdict = "The ship is bound for %s, not %s, so its ETA cannot be compared yet." % (last["destination"] or "an unknown port", b["pod"] or "your discharge port")
        elif last["comparable"] and last["drift_days"] is not None:
            d = last["drift_days"]
            kind = "agree" if abs(d) < 0.5 else "differ"
            verdict = ("Ship and line agree (within %d hours)." % max(1, round(abs(d) * 24))) if kind == "agree" else \
                "The ship expects to arrive %.1f days %s than the line." % (abs(d), "later" if d > 0 else "earlier")
        else:
            kind, verdict = "none", "The ship has not given an ETA."
        mine = None
        pp = conn.execute("SELECT lat, lon FROM ports WHERE locode=? AND lat IS NOT NULL", (b["pod_locode"],)).fetchone() if b["pod_locode"] else None
        if pp and not actual_dt and last and last["bound_for_pod"]:
            from .legs import own_eta
            mine = own_eta(dict(v), [{"ts": p["ts"], "speed_knots": p["speed_knots"]} for p in pos], (pp["lat"], pp["lon"]), now)
        rows.append({"booking_id": b["id"], "booking_no": b["booking_no"], "liner": b["liner"], "pol": b["pol"], "pod": b["pod"], "vessel": v["name"],
                     "status": b["status"], "line_eta": iso(line_now), "line_eta_first": b["eta_pod_original"], "line_changes": max(0, len(hist) - 1),
                     "ship_destination": v["dest_name"] or v["destination"], "ship_eta": last["ship_eta"] if last else None,
                     "ship_eta_kind": last["ship_eta_kind"] if last else None, "drift_days": last["drift_days"] if last else None,
                     "own_eta": mine["eta"] if mine else None, "own_eta_nm": mine["distance_nm"] if mine else None,
                     "kind": kind, "verdict": verdict, "actual_arrival": actual, "series": series[-30:]})
    scored = [s for r in rows for s in r["series"] if s["ship_error_days"] is not None and s["line_error_days"] is not None]
    summary = {"bookings": len(rows), "comparable_now": sum(1 for r in rows if r["kind"] in ("agree", "differ")),
               "not_comparable": sum(1 for r in rows if r["kind"] in ("elsewhere", "stale", "none")),
               "arrived": sum(1 for r in rows if r["kind"] == "arrived"), "scored_points": len(scored)}
    if scored:
        summary["ship_mean_abs_error_days"] = round(sum(abs(s["ship_error_days"]) for s in scored) / len(scored), 2)
        summary["line_mean_abs_error_days"] = round(sum(abs(s["line_error_days"]) for s in scored) / len(scored), 2)
        summary["winner"] = "ship" if summary["ship_mean_abs_error_days"] < summary["line_mean_abs_error_days"] else "line"
    return {"generated": iso(now), "summary": summary, "bookings": rows}


def text_report(res: Dict) -> str:
    out = ["ETA comparison, line (Terminal49) against the ship's own AIS, %s" % res["generated"], ""]
    for r in res["bookings"]:
        out.append("%s  %s -> %s  (%s, ship %s)" % (r["booking_no"], r["status"], r["pod"] or "?", r["liner"], r["vessel"]))
        out.append("    line ETA %s%s   ship heading for %s, ETA %s %s" % (
            r["line_eta"] or "n/a", " (changed %dx)" % r["line_changes"] if r["line_changes"] else "",
            r["ship_destination"] or "n/a", r["ship_eta"] or "n/a", "(%s)" % r["ship_eta_kind"] if r["ship_eta_kind"] else ""))
        if r.get("own_eta"):
            out.append("    our estimate from distance and speed: %s (%d nm)" % (r["own_eta"], r["own_eta_nm"]))
        out.append("    -> " + r["verdict"])
    s = res["summary"]
    out += ["", "Comparable now: %d of %d. Not comparable: %d. Arrived: %d." % (s["comparable_now"], s["bookings"], s["not_comparable"], s["arrived"])]
    if "winner" in s:
        out.append("Measured against real arrivals: ship off by %.2f days on average, line off by %.2f days -> the %s was closer."
                   % (s["ship_mean_abs_error_days"], s["line_mean_abs_error_days"], s["winner"]))
    else:
        out.append("No ship has arrived yet since tracking began, so nobody has been scored. Run again after the first arrival.")
    return "\n".join(out)
