"""Turns tracking data into findings: what is wrong, how bad, and what to do next.

Pure functions (no database writes, no email), so every rule is easy to test and to change.
Thresholds come from config.json -> "thresholds".
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from .db import parse
from .ingest import hub_waiting, tidy_port

DEFAULTS = {
    "plant_dwell_days": 7,        # days between gate-in at plant and dispatch
    "plant_to_sail_days": 10,     # days between plant dispatch and the vessel sailing
    "eta_slip_warn": 2,           # days later than the original ETA
    "eta_slip_crit": 5,
    "hub_wait_warn": 3,           # days waiting at a transshipment port
    "hub_wait_crit": 6,
    "stale_hours": 24,            # no fresh data from the vendor
    "free_time_warn_days": 2,
    "vessel_dark_hours": 48,      # no AIS position from the ship for this long while the cargo is on board
    "eta_drift_warn_days": 1,     # ship's own ETA differs from the line's ETA at the destination port
    "eta_drift_crit_days": 3,
    "anchored_hours": 24,         # ship has been at anchor this long (waiting for a berth or an order)
    "arrival_notice_days": 7,     # start the daily "arrives in N days" notice this many days before the ETA
    "arrival_alert_hour": 8,      # the notice for a new day is created from this local hour, so mail comes in the morning
    "pol_wait_warn": 5,           # days cargo has waited at the loading port (gated in or loaded) without the vessel sailing
    "pol_wait_crit": 10,
    "empty_return_warn": 5,       # days since a box left the discharge port without the empty coming back to the line
    "empty_return_crit": 8,       # (the vendor does not report free days, so this is YOUR own limit)
    "pod_wait_warn": 3,           # days cargo has sat at the discharge port after arriving, not yet gated out
    "pod_wait_crit": 7,
    "deviation_warn_nm": 200,     # ship is this far from the planned sea-lane route of its current leg
    "deviation_crit_nm": 500,
    "slow_knots": 6,              # under way but slower than this ...
    "slow_hours": 12,             # ... for this long, away from any port
    "escalate_hours": 24,          # a critical alert nobody acknowledged for this long is emailed to email.escalate_to
    "congestion_wait_days": 4,    # a port is congested when cargo there waits this long on average before pickup ...
    "congestion_ships": 2,        # ... or this many of our ships are lying at anchor close to it
    "congestion_radius_nm": 40,
    "congestion_notice_days": 10, # warn about shipments due within this many days
    "zone_alerts": 1,             # 1 = tell me when a ship enters a watch zone (Red Sea, Hormuz, ...), 0 = off
    "arrival_radius_nm": 10,      # a ship this close to the discharge port, slow or moored, counts as arrived (AIS)
}


@dataclass
class Finding:
    rule: str
    key: str                 # same problem = same key, so we email it once
    severity: str            # 'warn' or 'crit'
    title: str
    detail: str = ""
    action: str = ""
    exposure: Optional[float] = None


def _days(a: Optional[datetime], b: Optional[datetime]) -> Optional[int]:
    return None if a is None or b is None else round((a - b).total_seconds() / 86400)


def evaluate(b: dict, events: List[dict], now: datetime, th: Optional[Dict] = None,
             containers: Optional[List[dict]] = None, vessel: Optional[dict] = None,
             positions: Optional[List[dict]] = None, pod_port: Optional[dict] = None) -> List[Finding]:
    t = dict(DEFAULTS)
    t.update(th or {})
    out: List[Finding] = []
    if b["closed"] or b["status"] == "Delivered":
        return out
    liner = b["liner"] or "the shipping line"
    pod = b["pod"] or "destination"
    etd, etd0 = parse(b["etd_pol"]), parse(b["etd_pol_original"])
    eta, eta0 = parse(b["eta_pod"]), parse(b["eta_pod_original"])
    gate_in, dispatch = parse(b["plant_gate_in"]), parse(b["plant_dispatch"])
    sailed = any(e["type"] == "DEPARTED_POL" and not e["planned"] for e in events)

    # 1. cargo sitting in the plant too long
    if gate_in and not dispatch and (now - gate_in).days > t["plant_dwell_days"]:
        d = (now - gate_in).days
        out.append(Finding("plant_dwell", "gate-in", "crit" if d > 2 * t["plant_dwell_days"] else "warn",
                           "Still in plant %d days after gate-in" % d,
                           "Not yet dispatched from the plant.", "Plant to confirm the dispatch date today."))
    if dispatch and etd and (etd - dispatch).days > t["plant_to_sail_days"]:
        d = (etd - dispatch).days
        out.append(Finding("plant_to_sail", "d%d" % d, "warn",
                           "%d days between plant dispatch and sailing" % d,
                           "Dispatched %s, vessel sails %s." % (dispatch.date(), etd.date()),
                           "Check the cut-off date and rake or truck timing; the gap is idle time."))

    # 2. rollover, or the sailing date has passed without the vessel leaving
    rolled = [e for e in events if e["type"] == "ROLLED" and not e["planned"]]
    if etd and etd0 and (etd - etd0).days >= 2 or rolled:
        shift = (etd - etd0).days if etd and etd0 else 0
        out.append(Finding("rollover", "etd:%s" % (etd.date() if etd else "?"), "warn",
                           "Rolled over to a later vessel" + (", sailing %d days later" % shift if shift else ""),
                           "New sailing date: %s." % (etd.date() if etd else "unknown"),
                           "Ask %s for the earliest alternate vessel and tell the buyer the new ETA." % liner))
    elif etd and not sailed and etd < now - _td(1) and (gate_in or dispatch):
        out.append(Finding("etd_passed", "etd:%s" % etd.date(), "warn",
                           "Sailing date passed but vessel has not departed",
                           "Planned %s; no departure event from the line." % etd.date(),
                           "Ask %s whether the box was loaded or rolled." % liner))

    # 3. ETA slipping against the original plan
    slip = _days(eta, eta0)
    if slip is not None and slip >= t["eta_slip_warn"]:
        tier = "crit" if slip >= t["eta_slip_crit"] else "warn"
        out.append(Finding("eta_slip", "%s:%s" % (tier, eta.date()), tier,
                           "ETA %s is %d days later than the original" % (_fmt(eta), slip),
                           "Original ETA %s." % _fmt(eta0),
                           "Check the revised schedule and update the buyer."))

    # 4. waiting at a transshipment port
    hub, wait = hub_waiting(events, now)
    if hub and wait >= t["hub_wait_warn"]:
        tier = "crit" if wait >= t["hub_wait_crit"] else "warn"
        out.append(Finding("hub_wait", "%s:%s" % (hub, tier), tier,
                           "Waiting at %s for the onward vessel, %d days so far" % (tidy_port(hub), int(wait)),
                           "Normal transshipment wait is 1-3 days.",
                           "Ask %s for a confirmed onward vessel and sailing date." % liner))

    # 4b. waiting at the loading port or at the discharge port
    out += _stuck_findings(b, events, now, t, liner, pod)

    # 7. data from the vendor has gone quiet
    ls = parse(b["last_sync"])
    if ls and (now - ls).total_seconds() > t["stale_hours"] * 3600:
        out.append(Finding("stale", "d%s" % now.date(), "warn", "No fresh tracking data for over %d hours" % t["stale_hours"],
                           "Last update %s." % ls.strftime("%d %b %H:%M"), "Check the vendor feed or the carrier's website manually."))

    # 8. things only the container-level data shows
    out += _container_findings(b, events, containers or [], now, t)

    # 9. what the ship itself reports (AIS)
    out += _vessel_findings(b, events, vessel, positions or [], now, t)

    # 10. arrival notices: daily from 7 days before the ETA until the cargo arrives
    out += _arrival_findings(b, events, vessel, pod_port, now, t, positions)

    # 11. the discharge port is congested and this shipment is due there soon
    cong = (t.get("_congestion") or {}).get(b.get("pod_locode") or b.get("pod"))
    if cong and cong["congested"] and eta and sailed and not any(e["type"] in ("ARRIVED_POD", "DISCHARGED_POD") and not e["planned"] for e in events) \
            and -1 <= (eta - now).days <= t.get("congestion_notice_days", 10):
        out.append(Finding("port_congestion", "%s:%s" % (b.get("pod_locode") or pod, cong["avg_wait_days"] or 0), "warn",
                           "%s looks congested; this shipment is due %s" % (pod, eta.strftime("%d %b")),
                           "; ".join(cong["reasons"]).capitalize() + ".",
                           "Ask the line and your agent about berth delays and plan extra days for pickup."))
    return out


def _stuck_findings(b, events, now, t, liner, pod) -> List[Finding]:
    from .dwell import waiting_now
    out: List[Finding] = []
    w = waiting_now(events, now, "pol")
    if w and w["days"] >= t["pol_wait_warn"]:
        tier = "crit" if w["days"] >= t["pol_wait_crit"] else "warn"
        out.append(Finding("pol_wait", "%s:%s" % (w["port"], tier), tier,
                           "Cargo has been at %s for %d days and the vessel has not sailed" % (tidy_port(w["port"]) or "the loading port", int(w["days"])),
                           "At the loading port since %s (%d container%s)." % (parse(w["start"]).strftime("%d %b"), w["boxes"], "" if w["boxes"] == 1 else "s"),
                           "Ask %s whether the box is loaded, rolled or waiting for the vessel, and for the new sailing date." % liner))
    w = waiting_now(events, now, "pod")
    if w and w["days"] >= t["pod_wait_warn"]:
        tier = "crit" if w["days"] >= t["pod_wait_crit"] else "warn"
        out.append(Finding("pod_wait", "%s:%s" % (w["port"], tier), tier,
                           "Cargo has been sitting at %s for %d days, not yet gated out" % (tidy_port(w["port"]) or pod, int(w["days"])),
                           "Arrived %s (%d container%s). Check customs clearance, holds and unpaid fees." % (
                               parse(w["start"]).strftime("%d %b"), w["boxes"], "" if w["boxes"] == 1 else "s"),
                           "Arrange pickup and clearance now; every extra day risks demurrage and detention."))
    return out


def _nm(a, b) -> float:
    """Straight-line distance in nautical miles between two (lat, lon) points."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(h))


def _arrival_findings(b, events, vessel, pod_port, now, t, positions=None) -> List[Finding]:
    out: List[Finding] = []
    pod = b["pod"] or "the destination port"
    sailed = any(e["type"] == "DEPARTED_POL" and not e["planned"] for e in events)
    if not sailed:
        return out
    name = (vessel or {}).get("name") or b.get("vessel") or "the vessel"
    done = sorted((e for e in events if not e["planned"] and e["type"] in ("ARRIVED_POD", "DISCHARGED_POD", "VESSEL_BERTHED")
                   and (not b.get("pod_locode") or not e.get("locode") or e["locode"] == b["pod_locode"])), key=lambda e: e["ts"])
    # arrived: the line reported it, or the ship's own AIS puts it at the discharge port
    by_ais = None
    if not done and vessel and pod_port and vessel.get("lat") is not None and vessel.get("position_ts"):
        seen = parse(vessel["position_ts"])
        near = _nm((vessel["lat"], vessel["lon"]), (pod_port["lat"], pod_port["lon"]))
        slow = vessel.get("navstat") in (1, 5) or (vessel.get("speed_knots") is not None and vessel["speed_knots"] < 1.5)
        if seen and (now - seen).total_seconds() <= 12 * 3600 and near <= t["arrival_radius_nm"] and slow:
            by_ais = (seen, near)
    if done or by_ais:
        when = parse(done[0]["ts"]) if done else by_ais[0]
        how = ("reported by the shipping line (%s)" % done[0]["type"].replace("_", " ").lower()) if done else \
              "seen by the ship's own AIS, %.0f nm from the port; the line has not reported it yet" % by_ais[1]
        out.append(Finding("arrival", "arrived", "warn", "%s has ARRIVED at %s" % (name, pod),
                           "Arrival %s, %s." % (when.strftime("%d %b %H:%M"), how),
                           "Start customs clearance and arrange pickup and delivery now."))
        return out
    from .legs import best_eta
    best = best_eta(b, vessel, now)
    eta = parse(best["eta"])
    if not eta:
        return out
    # the day counter turns over at arrival_alert_hour, so the daily mail lands in the morning
    today = (now if now.hour >= t["arrival_alert_hour"] else now - timedelta(days=1)).date()
    days = (eta.date() - today).days
    extra = []
    if vessel and vessel.get("position_ts"):
        dest = ((vessel.get("destination") or "") + " " + (vessel.get("dest_locode") or "")).upper().replace(" ", "")
        if b.get("pod_locode") and b["pod_locode"].upper() in dest:
            ship_eta = parse(vessel.get("eta_predicted")) or parse(vessel.get("eta_ais"))
            if ship_eta and ship_eta >= now - timedelta(hours=6):
                extra.append("Ship's own ETA %s." % ship_eta.strftime("%d %b %H:%M"))
            if vessel.get("distance_remaining") is not None:
                extra.append("%d nm to go." % round(vessel["distance_remaining"]))
            elif pod_port and vessel.get("lat") is not None:
                extra.append("About %d nm from the port in a straight line." % round(_nm((vessel["lat"], vessel["lon"]), (pod_port["lat"], pod_port["lon"]))))
            if vessel.get("speed_knots") is not None:
                extra.append("Speed %.1f knots." % vessel["speed_knots"])
            if pod_port and pod_port.get("lat") is not None:
                from .legs import own_eta
                mine = own_eta(vessel, positions or [], (pod_port["lat"], pod_port["lon"]), now)
                if mine:
                    extra.append("Our estimate from distance and speed: %s (%d nm at %.1f kn)." % (
                        parse(mine["eta"]).strftime("%d %b %H:%M"), mine["distance_nm"], mine["speed_knots"]))
    line_eta = parse(b["eta_pod"])
    head = ("Best estimate %s (ship's own prediction; the line says %s). " % (eta.strftime("%d %b %H:%M"), line_eta.strftime("%d %b %H:%M"))
            if best["source"] == "ship" and line_eta else "Line's ETA %s. " % eta.strftime("%d %b %H:%M"))
    detail = head + " ".join(extra)
    if 0 <= days <= t["arrival_notice_days"]:
        hrs = (eta - now).total_seconds() / 3600
        when = "today" if days == 0 else "tomorrow" if days == 1 else "in %d days" % days
        if 0 < hrs <= 48:
            when += " (about %d hours)" % max(1, round(hrs))
        out.append(Finding("arrival", "in:%d" % days, "warn" if days <= 2 else "info",
                           "%s arrives at %s %s" % (name, pod, when), detail.strip(),
                           "Book the truck, line up customs clearance and tell the buyer." if days <= 2
                           else "Plan clearance and delivery for the arrival date."))
    elif days < 0:
        late = -days
        out.append(Finding("arrival", "overdue:%d" % late, "crit" if late > 3 else "warn",
                           "%s was due at %s %d day%s ago and no arrival is reported" % (name, pod, late, "" if late == 1 else "s"),
                           detail.strip(), "Ask the line where the cargo is and for a new arrival date."))
    return out


def _vessel_findings(b, events, vessel, positions, now, t) -> List[Finding]:
    out: List[Finding] = []
    if not vessel or not vessel.get("position_ts"):
        return out
    loaded = any(e["type"] == "LOADED_POL" and not e["planned"] for e in events)
    if not loaded or b["status"] in ("At POD", "Delivered"):
        return out
    name = vessel.get("name") or b["vessel"] or "the vessel"
    seen = parse(vessel["position_ts"])
    age_h = (now - seen).total_seconds() / 3600 if seen else 0

    # silent ship: no position for days although the cargo is on board
    if age_h >= t["vessel_dark_hours"]:
        d = int(age_h // 24)
        tier = "crit" if (age_h >= 2 * t["vessel_dark_hours"] and b["status"] in ("Mid Sea", "Transshipment")) else "warn"
        out.append(Finding("vessel_dark", tier, tier,
                           "%s has sent no position for %d days" % (name, d),
                           "Last position %s (%s)." % (seen.strftime("%d %b %H:%M"), vessel.get("zone") or "area unknown"),
                           "Ask the line where the vessel is. Its AIS may be switched off, or it may be out of receiver range (common in port approaches and rivers)."))
        return out                                    # the other checks need a fresh position

    # the ship's own ETA against the line's ETA, only when the ship is bound for our discharge port
    eta_line = parse(b["eta_pod"])
    ship_eta = parse(vessel.get("eta_predicted")) or parse(vessel.get("eta_ais"))
    dest = ((vessel.get("destination") or "") + " " + (vessel.get("dest_locode") or "")).upper().replace(" ", "")
    pod_loc = (b.get("pod_locode") or "").upper()
    if eta_line and ship_eta and pod_loc and pod_loc in dest:
        drift = (ship_eta - eta_line).total_seconds() / 86400
        if abs(drift) >= t["eta_drift_warn_days"]:
            later = drift > 0
            out.append(Finding("vessel_eta", "%s:%d" % ("late" if later else "early", int(abs(drift))),
                               "crit" if abs(drift) >= t["eta_drift_crit_days"] and later else "warn",
                               "%s expects to arrive %.0f days %s than the line's ETA" % (name, abs(drift), "later" if later else "earlier"),
                               "Ship ETA %s, line ETA %s." % (ship_eta.strftime("%d %b %H:%M"), eta_line.strftime("%d %b %H:%M")),
                               "Ask the line to confirm the arrival date; plan the pickup and delivery for the new date."))

    # long wait at anchor
    recent = [r for r in positions if r.get("ts") and (now - parse(r["ts"])).total_seconds() <= 72 * 3600]
    if recent and all(r.get("navstat") == 1 for r in recent):
        span_h = (parse(recent[-1]["ts"]) - parse(recent[0]["ts"])).total_seconds() / 3600
        if span_h >= t["anchored_hours"]:
            out.append(Finding("vessel_anchored", "anchored", "warn",
                               "%s has been at anchor for over %d hours" % (name, int(span_h)),
                               "Position %s, %s." % ("%.2f, %.2f" % (vessel["lat"], vessel["lon"]), vessel.get("zone") or "area unknown"),
                               "Ask the line or port whether the vessel is waiting for a berth and when it will move."))
    out += _watch_findings(b, events, vessel, positions, now, t, name)
    return out


def _watch_findings(b, events, vessel, positions, now, t, name) -> List[Finding]:
    from . import watch
    out: List[Finding] = []
    liner = b["liner"] or "the shipping line"
    pos_txt = "Position %.2f, %.2f" % (vessel["lat"], vessel["lon"]) if vessel.get("lat") is not None else ""

    dev = watch.deviation(vessel, events, now, bool(t.get("_avoid_red_sea")))
    if dev and dev["off_nm"] >= t["deviation_warn_nm"]:
        tier = "crit" if dev["off_nm"] >= t["deviation_crit_nm"] else "warn"
        out.append(Finding("deviation", tier, tier,
                           "%s is about %d nm off the usual route from %s to %s" % (name, dev["off_nm"], dev["from"], dev["to"]),
                           "%s. The planned route follows the main sea lanes, so the ship may be calling at another port, avoiding an area, or heading elsewhere." % pos_txt,
                           "Ask %s whether the route or the ports of call have changed, and for the new arrival date." % liner))

    if t.get("zone_alerts", 1):
        zones = t.get("_zones")
        from .watch import DEFAULT_ZONES
        for z in watch.zones_inside(vessel, DEFAULT_ZONES if zones is None else {k: tuple(v) for k, v in zones.items()}, now):
            out.append(Finding("zone", z["zone"], "warn" if t.get("_avoid_red_sea") and "Red Sea" in z["zone"] else "info",
                               "%s is in the %s" % (name, z["zone"]), "%s. %s" % (pos_txt, z["why"]),
                               "Expect possible delays or route changes; ask %s for an update if the ETA moves." % liner))

    from .legs import PORT_XY
    slow = watch.slow_at_sea(vessel, positions, list(PORT_XY.values()), now, t["slow_knots"], t["slow_hours"])
    if slow:
        stopped = slow["kind"] == "stopped"
        out.append(Finding("slow_at_sea", slow["kind"], "crit" if stopped else "warn",
                           "%s has been %s at sea for about %d hours" % (name, "stopped" if stopped else "crawling (%.1f knots)" % slow["avg_knots"], slow["hours"]),
                           "%s. Not at a port or at anchor since %s." % (pos_txt, parse(slow["since"]).strftime("%d %b %H:%M")),
                           "Ask %s whether the vessel has a problem (breakdown, weather, waiting for orders) and for a revised arrival date." % liner))
    return out


def _empty_return_findings(b, events, now, t, liner, pod) -> List[Finding]:
    """Boxes that left the discharge port (gate-out) but whose empty has not been reported back (EMPTY_IN) yet.
    The vendor gives no free days, so the limits are the user's own (empty_return_warn / empty_return_crit)."""
    out_at, back = {}, set()
    for e in events:
        if e["planned"] or not e["container_no"]:
            continue
        if e["type"] == "GATE_OUT_POD":
            out_at[e["container_no"]] = max(e["ts"], out_at.get(e["container_no"], ""))
        elif e["type"] == "EMPTY_IN":
            back.add(e["container_no"])
    late = []
    for no, ts in out_at.items():
        d = parse(ts)
        if no in back or d is None:
            continue
        days = (now - d).days
        if days >= t["empty_return_warn"]:
            late.append((no, days))
    if not late:
        return []
    worst = max(d for _, d in late)
    tier = "crit" if worst >= t["empty_return_crit"] else "warn"
    return [Finding("empty_return", tier, tier,
                    "%d empty container%s not returned, %d days since pickup at %s" % (len(late), "" if len(late) == 1 else "s", worst, pod),
                    "Not yet returned: %s. Your limit is %d days (set in Settings)." % (", ".join(sorted(n for n, _ in late)), t["empty_return_warn"]),
                    "Return the empties to %s's depot before detention charges grow." % liner)]


def _container_findings(b, events, containers, now, t) -> List[Finding]:
    out: List[Finding] = []
    liner = b["liner"] or "the shipping line"
    pod = b["pod"] or "destination"
    # boxes of one booking that are not at the same stage (one box rolled, held back or lost)
    last = {}
    for e in sorted((e for e in events if not e["planned"] and e["container_no"]), key=lambda e: e["ts"]):
        last[e["container_no"]] = e["type"]
    if len(set(last.values())) > 1 and len(last) > 1:
        groups: Dict[str, List[str]] = {}
        for c, ty in last.items():
            groups.setdefault(ty, []).append(c)
        out.append(Finding("split", ",".join(sorted(groups)), "warn", "Containers of this booking are at different stages",
                           "; ".join("%s: %s" % (ty, ", ".join(sorted(cs))) for ty, cs in sorted(groups.items())),
                           "Ask %s why the boxes were separated and whether the cargo will arrive together." % liner))
    for c in containers:
        no = c["container_no"]
        holds = json.loads(c["holds"] or "[]") if isinstance(c.get("holds"), str) or c.get("holds") is None else c["holds"]
        if holds:
            out.append(Finding("hold", "%s:%s" % (no, ",".join(map(str, holds))), "crit",
                               "%s has a hold at %s: %s" % (no, pod, ", ".join(map(str, holds))),
                               "The terminal will not release the box while the hold is on.",
                               "Clear the hold with the terminal or %s (customs, freight or documents)." % liner))
        fees = json.loads(c["fees"] or "[]") if isinstance(c.get("fees"), str) or c.get("fees") is None else c["fees"]
        if fees:
            out.append(Finding("fees", "%s:%d" % (no, len(fees)), "warn", "%s has unpaid terminal fees at %s" % (no, pod),
                               ", ".join("%s %s" % (f.get("type"), f.get("amount") or "") for f in fees),
                               "Pay or dispute the fees so pickup is not blocked."))
        lfd = parse(c.get("pickup_lfd"))
        if lfd and not c.get("full_out_at"):
            left = (lfd.date() - now.date()).days
            if left <= t["free_time_warn_days"]:
                out.append(Finding("last_free_day", "%s:%d" % (no, max(left, -1)), "crit" if left < 0 else "warn",
                                   "%s: last free day %s" % (no, "was %s" % lfd.strftime("%d %b") if left < 0 else lfd.strftime("%d %b")),
                                   "%s days of free time left at %s." % (max(left, 0), pod),
                                   "Pick the box up or ask for an extension before demurrage starts."))
    out += _empty_return_findings(b, events, now, t, liner, pod)
    if b.get("tracking_stopped"):
        out.append(Finding("tracking_stopped", str(b["tracking_stopped"]), "crit", "Tracking has stopped for this booking",
                           "The vendor reports: %s." % b["tracking_stopped"], "Re-register the booking or check the number with %s." % liner))
    lc = parse(b.get("line_checked_at"))
    if lc and (now - lc).total_seconds() > t["stale_hours"] * 3600:
        out.append(Finding("line_stale", "d%s" % now.date(), "warn", "The shipping line has not been reachable for over %d hours" % t["stale_hours"],
                           "Last successful check %s." % lc.strftime("%d %b %H:%M"), "The data may be out of date; check the line's website."))
    return out


def _td(days: int):
    from datetime import timedelta
    return timedelta(days=days)


def _fmt(d: Optional[datetime]) -> str:
    return d.strftime("%d %b") if d else "n/a"
