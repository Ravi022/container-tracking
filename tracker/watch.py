"""Watching the ship itself: off its route, inside a risk area, or crawling at sea.

All three work from the ship's real AIS positions (never from an estimate) and say what they saw and how old it is.

* Route deviation: distance from the ship to the sea-lane route of its current leg (last port left to the next port).
  The sea lanes are hand-placed points in open water, so they are only a guide. The default limits (200 nm warn, 400 nm
  critical) are wide on purpose: they catch a ship that has really gone elsewhere (diverted round the Cape, wrong ocean),
  not one that is a few miles off the line.
* Watch zones: boxes on the map (Red Sea and Gulf of Aden, Strait of Hormuz, Black Sea, and so on). Entering one gives a notice;
  they come from `config.json` ("watch_zones") and can be changed there. A zone only counts when its alert is switched on.
* Slow at sea: under way but crawling (below `slow_knots`) for `slow_hours`, away from any port. Stopped dead at sea
  (below 1 knot, not anchored or moored) for `slow_hours` is reported as critical (breakdown, drifting, waiting for orders).
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from .db import parse
from .geo import _stops, haversine_nm, sea_route

# name -> (south, west, north, east, why it matters)
DEFAULT_ZONES: Dict[str, Tuple[float, float, float, float, str]] = {
    "Red Sea and Gulf of Aden": (11.0, 32.0, 30.0, 53.0, "Security risk and war-risk insurance; many lines divert round the Cape."),
    "Strait of Hormuz and Gulf of Oman": (23.5, 54.0, 27.5, 60.0, "Regional tension; delays and insurance surcharges are possible."),
    "Black Sea": (40.5, 27.5, 47.5, 42.0, "War-risk area."),
    "Somali coast and Indian Ocean piracy area": (-2.0, 44.0, 12.0, 65.0, "Piracy risk; ships often sail armed guards or change route."),
}

MOORED, ANCHORED = (5,), (1,)


def _xy(p: Tuple[float, float], ref_lat: float) -> Tuple[float, float]:
    """Flat map in nautical miles around a latitude, good enough for tens to hundreds of miles."""
    return (p[1] * 60.0 * math.cos(math.radians(ref_lat)), p[0] * 60.0)


def cross_track_nm(pt: Tuple[float, float], line: List[Tuple[float, float]]) -> float:
    """Shortest distance in nm from `pt` to the polyline `line` (lat, lon points)."""
    if not line:
        return 0.0
    if len(line) == 1:
        return haversine_nm(pt, line[0])
    best = 1e18
    for a, b in zip(line, line[1:]):
        lat0 = (pt[0] + a[0] + b[0]) / 3.0
        px, py = _xy(pt, lat0)
        ax, ay = _xy(a, lat0)
        bx, by = _xy(b, lat0)
        dx, dy = bx - ax, by - ay
        seg2 = dx * dx + dy * dy
        u = 0.0 if seg2 == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg2))
        best = min(best, math.hypot(px - (ax + u * dx), py - (ay + u * dy)))
    return best


def current_leg(events: List[dict]) -> Optional[Tuple[dict, dict]]:
    """(port left, next port) of the leg the cargo is on, from the line's events, or None when it is not under way."""
    stops = _stops([dict(e, lat=e.get("lat"), lon=e.get("lon"), locode=e.get("locode") or "", location=e.get("location") or "") for e in events])
    last_real = None
    for i, s in enumerate(stops):
        if not s["planned"] and any(t in ("DEPARTED_POL", "DEPARTED_TS") for t in s["types"]):
            last_real = i
    if last_real is None or last_real + 1 >= len(stops):
        return None
    return stops[last_real], stops[last_real + 1]


def deviation(vessel: Optional[dict], events: List[dict], now: datetime, avoid_red_sea: bool = False,
              max_age_h: float = 48.0) -> Optional[dict]:
    """How far the ship is from the planned sea-lane route of its current leg, or None when it cannot be judged."""
    if not vessel or vessel.get("lat") is None or not vessel.get("position_ts"):
        return None
    fix = parse(vessel["position_ts"])
    if fix is None or (now - fix).total_seconds() / 3600 > max_age_h:
        return None
    leg = current_leg(events)
    if not leg:
        return None
    a, b = leg
    line = sea_route((a["lat"], a["lon"]), (b["lat"], b["lon"]), avoid_red_sea)
    pt = (vessel["lat"], vessel["lon"])
    # near either end the ship is in port approaches, where the hand-placed lane is not meant to be exact
    if min(haversine_nm(pt, (a["lat"], a["lon"])), haversine_nm(pt, (b["lat"], b["lon"]))) < 120:
        return None
    return {"off_nm": round(cross_track_nm(pt, line)), "from": a["name"], "to": b["name"], "fix_at": vessel["position_ts"]}


def zones_inside(vessel: Optional[dict], zones: Optional[Dict] = None, now: Optional[datetime] = None, max_age_h: float = 48.0) -> List[dict]:
    """Watch zones the ship's last real position is inside."""
    if not vessel or vessel.get("lat") is None or not vessel.get("position_ts"):
        return []
    fix = parse(vessel["position_ts"])
    if fix is None or (now and (now - fix).total_seconds() / 3600 > max_age_h):
        return []
    out = []
    for name, z in (zones if zones is not None else DEFAULT_ZONES).items():
        s, w, n, e = z[:4]
        if s <= vessel["lat"] <= n and w <= vessel["lon"] <= e:
            out.append({"zone": name, "why": z[4] if len(z) > 4 else ""})
    return out


def slow_at_sea(vessel: Optional[dict], positions: List[dict], ports_xy: List[Tuple[float, float]], now: datetime,
                slow_knots: float, slow_hours: float, port_radius_nm: float = 40.0) -> Optional[dict]:
    """The last real positions covering `slow_hours`, all below `slow_knots`, under way, away from every port.
    Returns {"kind": "slow"|"stopped", "hours", "avg_knots", ...} or None."""
    if not vessel or vessel.get("lat") is None:
        return None
    pts = [p for p in positions if p.get("ts") and parse(p["ts"]) and p.get("speed_knots") is not None and (now - parse(p["ts"])).total_seconds() <= 96 * 3600]
    pts.sort(key=lambda p: p["ts"])
    if len(pts) < 2:
        return None
    last = parse(pts[-1]["ts"])
    if (now - last).total_seconds() > 36 * 3600:
        return None
    run = []                                           # the latest unbroken stretch of slow positions
    for p in reversed(pts):
        if p["speed_knots"] < slow_knots and p.get("navstat") not in MOORED + ANCHORED:
            run.append(p)
        else:
            break
    if len(run) < 2:
        return None
    span_h = (parse(run[0]["ts"]) - parse(run[-1]["ts"])).total_seconds() / 3600
    if span_h < slow_hours:
        return None
    if any(p.get("lat") is not None and any(haversine_nm((p["lat"], p["lon"]), q) < port_radius_nm for q in ports_xy) for p in (run[0], run[-1])):
        return None
    if vessel.get("lat") is not None and any(haversine_nm((vessel["lat"], vessel["lon"]), q) < port_radius_nm for q in ports_xy):
        return None
    avg = sum(p["speed_knots"] for p in run) / len(run)
    return {"kind": "stopped" if max(p["speed_knots"] for p in run) < 1.0 else "slow", "hours": round(span_h), "avg_knots": round(avg, 1),
            "since": run[-1]["ts"]}
