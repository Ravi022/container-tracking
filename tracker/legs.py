"""One vessel per leg, and our own ETA from distance and speed.

A shipment is rarely carried by one ship: a feeder to the hub, a mother vessel onward, sometimes a third. The events carry
the vessel and voyage for each step, so every leg of the journey (port to port) gets its own ship, voyage, status and times.

A voyage number that changes between the departure and the planned arrival of the same leg means another vessel takes
over before the end, at a port the line has not listed. The leg says so instead of pretending one ship does it all.

Own ETA (active leg only):  the ship's last real AIS position, the sea-lane route from there to the leg's destination, and
the ship's recent average speed (positions of the last 48 h while under way, else its current speed).
    ETA = time of the fix + distance remaining / speed
It is an estimate of arriving without stopping or slowing, measured to the port, not the berth. It is also worked out for
the port the ship's own AIS says it is heading for, when we know that port's coordinates, which cross-checks the vendor's ETA.
"""
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from .db import iso, parse
from .geo import _stops, length_nm, sea_route
from .rules import _nm

ARRIVE_TYPES = ("ARRIVED_TS", "ARRIVED_POD", "VESSEL_BERTHED", "DISCHARGED_TS", "DISCHARGED_POD")
DEPART_TYPES = ("DEPARTED_POL", "DEPARTED_TS")
BOARD_TYPES = ("LOADED_POL", "LOADED_TS", "DEPARTED_POL", "DEPARTED_TS")

# Approximate port coordinates, used only to cross-check where a ship says it is heading when the vendor gave no
# coordinates for that port. Values are rounded; they place a ship near a port, not at a berth.
PORT_XY = {
    "EGSCN": (29.60, 32.35), "EGPSD": (31.26, 32.30), "ESALG": (36.13, -5.43), "MAPTM": (35.89, -5.50), "MACAS": (33.61, -7.60),
    "LKCMB": (6.94, 79.85), "SGSIN": (1.27, 103.77), "MYPKG": (3.00, 101.39), "MYTPP": (1.36, 103.55), "INCCU": (22.54, 88.30),
    "INHAL": (22.04, 88.09), "INMUN": (22.74, 69.70), "INNSA": (18.95, 72.95), "INMAA": (13.08, 80.30), "INVTZ": (17.69, 83.30),
    "OMSLL": (16.95, 54.00), "OMSOH": (24.50, 56.63), "AEJEA": (25.01, 55.06), "VNHPH": (20.86, 106.72), "VNDAD": (16.12, 108.22),
    "VNSGN": (10.77, 106.75), "CIABJ": (5.30, -4.01), "NGLOS": (6.45, 3.39), "GRPIR": (37.94, 23.64), "ITGOA": (44.41, 8.92),
}


def ais_locode(v: Optional[dict]) -> Optional[str]:
    """The 5-letter port code in a ship's AIS destination ('HAIPHONG VNHPH', 'IN CCU', 'EGSCN'), if there is one."""
    if not v:
        return None
    for raw in ((v.get("dest_locode") or ""), (v.get("destination") or "")):
        t = raw.upper().replace(" ", "")
        if len(t) == 5 and t.isalpha():
            return t
        for w in raw.upper().split():
            if len(w) == 5 and w.isalpha() and w in PORT_XY:
                return w
    return None


def recent_speed(positions: List[dict], vessel: Optional[dict], now: datetime, hours: int = 48) -> Optional[float]:
    """Average speed over the last `hours` while under way (3 knots or more); else the current speed if it is under way."""
    cut = now - timedelta(hours=hours)
    sp = [p["speed_knots"] for p in positions if p.get("speed_knots") is not None and p["speed_knots"] >= 3 and parse(p["ts"]) and parse(p["ts"]) >= cut]
    if sp:
        return round(sum(sp) / len(sp), 1)
    cur = (vessel or {}).get("speed_knots")
    return round(cur, 1) if cur is not None and cur >= 3 else None


def own_eta(vessel: Optional[dict], positions: List[dict], dest_xy, now: datetime, avoid_red_sea: bool = False,
            max_age_h: float = 72.0) -> Optional[Dict]:
    """Own ETA to `dest_xy` from the ship's last real position, or None when there is nothing solid to base it on."""
    if not vessel or vessel.get("lat") is None or not vessel.get("position_ts") or not dest_xy:
        return None
    fix = parse(vessel["position_ts"])
    if fix is None or (now - fix).total_seconds() / 3600 > max_age_h:
        return None
    speed = recent_speed(positions, vessel, now)
    if not speed:
        return None
    pts = sea_route((vessel["lat"], vessel["lon"]), tuple(dest_xy), avoid_red_sea)
    nm = round(length_nm(pts))
    eta = fix + timedelta(hours=nm / speed)
    return {"eta": iso(eta), "distance_nm": nm, "speed_knots": speed, "fix_at": vessel["position_ts"],
            "fix_age_h": round((now - fix).total_seconds() / 3600, 1)}


def best_eta(b: dict, vessel: Optional[dict], now: Optional[datetime] = None, window_days: float = 7.0, max_age_h: float = 24.0) -> Dict:
    """The one ETA to plan with. The shipping line's ETA stays the default. It switches to the vendor's predicted ETA only when
    all of these hold: the ship is heading for OUR discharge port, its position is under `max_age_h` old, the vendor gave a
    prediction that is not already in the past, and the arrival is within `window_days` (by either figure).
    `reason` always says why the line's or the ship's figure was chosen."""
    now = now or datetime.now()
    line = parse(b.get("eta_pod"))
    out = {"eta": iso(line), "source": "line", "label": "Shipping line", "line_eta": iso(line), "ship_eta": None,
           "shift_days": 0.0, "reason": ""}
    if b.get("status") in ("At POD", "Delivered"):
        out["reason"] = "The cargo has reached the discharge port."
        return out
    if not vessel or not vessel.get("position_ts"):
        out["reason"] = "No ship position yet, so the line's ETA is used."
        return out
    dest = ((vessel.get("destination") or "") + " " + (vessel.get("dest_locode") or "")).upper().replace(" ", "")
    ship = parse(vessel.get("eta_predicted"))
    out["ship_eta"] = iso(ship)
    fix = parse(vessel["position_ts"])
    age = (now - fix).total_seconds() / 3600 if fix else None
    if not (b.get("pod_locode") and b["pod_locode"].upper() in dest):
        out["reason"] = "The ship is not heading for the discharge port yet, so its ETA does not apply. The line's ETA is used."
    elif age is None or age > max_age_h:
        out["reason"] = "The ship's last position is %s old (limit %d h), so the line's ETA is used." % (
            "%d h" % round(age) if age is not None else "unknown", max_age_h)
    elif not ship or ship < now - timedelta(hours=6):
        out["reason"] = "The ship has no current predicted ETA, so the line's ETA is used."
    elif min(x for x in (ship, line) if x) - now > timedelta(days=window_days):
        out["reason"] = "Arrival is more than %d days away; the ship's prediction is not reliable that far out, so the line's ETA is used." % window_days
    else:
        out.update(eta=iso(ship), source="ship", label="Ship's predicted ETA",
                   reason="The ship is heading for the discharge port, its position is %s old and arrival is within %d days, so its own prediction is closer than the line's." % (
                       "under an hour" if age < 1 else "%d h" % round(age), window_days))
        if line:
            out["shift_days"] = round((ship - line).total_seconds() / 86400, 2)
    return out


def eta_sources(b: dict, vessel: Optional[dict], positions: List[dict], pod_xy, line_changes: int,
                now: Optional[datetime] = None, avoid_red_sea: bool = False) -> Dict:
    """Every ETA we hold for the discharge port, with its source, for the view-only panel. Each row says whether it applies and,
    if not, why. `diff_days` is against the shipping line's ETA."""
    now = now or datetime.now()
    best = best_eta(b, vessel, now)
    line = parse(b.get("eta_pod"))
    has = bool(vessel and vessel.get("position_ts"))
    dest = ((vessel or {}).get("destination") or "") + " " + ((vessel or {}).get("dest_locode") or "")
    bound = bool(has and b.get("pod_locode") and b["pod_locode"].upper() in dest.upper().replace(" ", ""))
    where = (vessel or {}).get("destination") or "another port"

    def row(key, label, eta, applies, note, reason=None):
        d = parse(eta)
        return {"key": key, "label": label, "eta": iso(d), "applies": bool(applies and d), "note": note,
                "reason": None if applies and d else (reason or "No figure available."),
                "diff_days": round((d - line).total_seconds() / 86400, 2) if d and line and key != "line" else None}

    rows = [row("line", "Shipping line", b.get("eta_pod"), True, "changed %d time%s" % (line_changes, "" if line_changes == 1 else "s") if line_changes else "never changed")]
    pred, crew = (vessel or {}).get("eta_predicted"), (vessel or {}).get("eta_ais")
    nb = None if bound else ("No ship position yet." if not has else "Ship is heading for %s, not %s." % (where, b.get("pod") or "the discharge port"))
    rows.append(row("vendor", "Ship, vendor prediction", pred, bound and bool(pred) and parse(pred) >= now - timedelta(hours=6),
                    "Zylalabs prediction", nb or ("The vendor gave no prediction." if not pred else "Already in the past.")))
    rows.append(row("crew", "Ship, typed by crew", crew, bound and bool(crew) and parse(crew) >= now - timedelta(hours=6),
                    "entered in AIS by the crew", nb or ("The crew entered no ETA." if not crew else "Already in the past, not updated by the crew.")))
    mine = own_eta(vessel, positions, pod_xy, now, avoid_red_sea) if pod_xy else None
    rows.append(row("own", "Our calculation", (mine or {}).get("eta"), bool(mine),
                    ("%s nm at %s kn, straight to the port, so the earliest possible" % (format(mine["distance_nm"], ","), mine["speed_knots"])) if mine else "",
                    "No fresh ship position or speed." if has else "No ship position yet."))
    return {"best": best, "rows": rows}


def _ev(events, key, types, planned=None):
    return [e for e in events if (e["locode"] or e["location"]) == key and e["type"] in types and (planned is None or bool(e["planned"]) == planned)]


def compute(b: dict, events: List[dict], vessels: Dict[str, dict], positions: Dict[str, List[dict]], port_xy: Dict[str, tuple],
            now: Optional[datetime] = None, avoid_red_sea: bool = False) -> List[Dict]:
    now = now or datetime.now()
    stops = _stops(events)
    legs: List[Dict] = []
    for x, y in zip(stops, stops[1:]):
        dep_all = _ev(events, x["key"], BOARD_TYPES, False) or _ev(events, x["key"], BOARD_TYPES, True)
        dep_all.sort(key=lambda e: e["ts"])
        dep = dep_all[-1] if dep_all else None
        arr = sorted(_ev(events, y["key"], ARRIVE_TYPES), key=lambda e: e["ts"])
        arr_vessel = next((e for e in reversed(arr) if e.get("vessel")), None)
        name = (dep or {}).get("vessel") or (arr_vessel or {}).get("vessel") or None
        dep_voy = (dep or {}).get("voyage") or None
        arr_voy = next((e["voyage"] for e in reversed(arr) if e.get("voyage")), None)
        sailed = _ev(events, x["key"], DEPART_TYPES, False)
        arrived = _ev(events, y["key"], ARRIVE_TYPES, False)
        exp = _ev(events, y["key"], ARRIVE_TYPES, True)
        status = "done" if (not y["planned"]) else "active" if sailed else "planned"
        v = vessels.get(name) if name else None
        leg = {"from": x["name"], "from_locode": x["key"], "to": y["name"], "to_locode": y["key"], "status": status,
               "vessel": name, "voyage": dep_voy or arr_voy, "imo": v["imo"] if v else None,
               "departed": max((e["ts"] for e in sailed), default=None),
               "arrived": min((e["ts"] for e in arrived), default=None), "arrival_expected": min((e["ts"] for e in exp), default=None),
               "route_nm": round(length_nm(sea_route((x["lat"], x["lon"]), (y["lat"], y["lon"]), avoid_red_sea))),
               "vessel_to_be_named": name is None,
               "voyage_changes": bool(dep_voy and arr_voy and dep_voy != arr_voy and y["planned"]),
               "arrival_voyage": arr_voy, "own_eta": None, "own_eta_ais_dest": None, "ais": None}
        if leg["voyage_changes"]:
            leg["note"] = ("The voyage changes from %s to %s before %s, so another vessel takes over at a port the line has not listed." %
                           (dep_voy, arr_voy, y["name"]))
        if status == "active" and v:
            pos = positions.get(v["imo"], [])
            leg["own_eta"] = own_eta(v, pos, (y["lat"], y["lon"]), now, avoid_red_sea)
            code = ais_locode(v)
            if code and code != y["key"]:
                xy = port_xy.get(code) or PORT_XY.get(code)
                if xy:
                    e2 = own_eta(v, pos, xy, now, avoid_red_sea)
                    if e2:
                        e2.update(port=code, vendor_eta=v.get("eta_predicted") or v.get("eta_ais"), vendor_nm=v.get("distance_remaining"))
                        leg["own_eta_ais_dest"] = e2
            fix = parse(v.get("position_ts"))
            leg["ais"] = {"age_h": round((now - fix).total_seconds() / 3600, 1) if fix else None, "lat": v.get("lat"), "lon": v.get("lon"),
                          "speed": v.get("speed_knots"), "destination": v.get("destination"), "zone": v.get("zone"),
                          "navstat": v.get("navstat")}
        legs.append(leg)
    return legs
