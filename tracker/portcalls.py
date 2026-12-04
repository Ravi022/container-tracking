"""Port-call timeline for one shipment: every port on its route with what the line reported and what the ship's AIS shows.

Per port:
  arrived / departed   from the line's events (actual, or planned when not happened yet)
  loaded / discharged  when boxes went on or off the ship there
  AIS evidence         first and last stored position within `radius_nm` of the port, and the ship's own "left that port"
                       time from its voyage data when that port was its last one
  hours in port        arrival to departure, or arrival to now while the ship is still there
The line's times are what the carrier says; the AIS times are what the ship did. Both are shown side by side.
"""
from datetime import datetime
from typing import Dict, List, Optional

from .db import iso, parse
from .geo import _stops
from .rules import _nm

ARRIVE = ("ARRIVED_TS", "ARRIVED_POD", "VESSEL_BERTHED")
DISCHARGE = ("DISCHARGED_TS", "DISCHARGED_POD")
LOAD = ("LOADED_POL", "LOADED_TS")
DEPART = ("DEPARTED_POL", "DEPARTED_TS")


def _first(evs, types, planned):
    xs = sorted(e["ts"] for e in evs if e["type"] in types and bool(e["planned"]) == planned)
    return xs[0] if xs else None


def _last(evs, types, planned):
    xs = sorted(e["ts"] for e in evs if e["type"] in types and bool(e["planned"]) == planned)
    return xs[-1] if xs else None


def compute(b: dict, events: List[dict], vessel: Optional[dict], positions: List[dict], now: Optional[datetime] = None,
            radius_nm: float = 15.0) -> List[Dict]:
    now = now or datetime.now()
    stops = _stops(events)
    out: List[Dict] = []
    reached = [i for i, s in enumerate(stops) if not s["planned"]]
    last_reached = reached[-1] if reached else -1
    for i, s in enumerate(stops):
        evs = [e for e in events if (e["locode"] or e["location"]) == s["key"]]
        role = "Port of loading" if i == 0 else "Port of discharge" if i == len(stops) - 1 else "Transshipment port"
        arrived = _first(evs, ARRIVE, False) or _first(evs, DISCHARGE, False)
        departed = _last(evs, DEPART, False)
        near = [p for p in positions if p.get("lat") is not None and _nm((p["lat"], p["lon"]), (s["lat"], s["lon"])) <= radius_nm]
        ais_first, ais_last = (near[0]["ts"], near[-1]["ts"]) if near else (None, None)
        ais_departed = None
        if vessel and vessel.get("last_port_locode") and s["key"] == vessel["last_port_locode"] and vessel.get("last_departed"):
            ais_departed = vessel["last_departed"]
        dep_any = parse(departed or ais_departed)
        arr_any = parse(arrived or ais_first)
        dwell = None
        if arr_any:
            end = dep_any or (now if i == last_reached and not departed else None)
            if end and end >= arr_any:
                dwell = round((end - arr_any).total_seconds() / 3600, 1)
        state = "expected" if s["planned"] else "in_port" if (i == last_reached and not dep_any and arr_any and i > 0) else "done"
        out.append({"port": s["name"], "locode": s["key"], "role": role, "state": state,
                    "line_arrived": arrived, "line_arrival_expected": _first(evs, ARRIVE + DISCHARGE, True),
                    "line_discharged": _first(evs, DISCHARGE, False), "line_loaded": _last(evs, LOAD, False),
                    "line_departed": departed, "line_departure_expected": _last(evs, DEPART, True),
                    "ais_first_near": ais_first, "ais_last_near": ais_last, "ais_fixes_near": len(near), "ais_departed": ais_departed,
                    "hours_in_port": dwell, "boxes": len({e["container_no"] for e in evs if e["container_no"] and not e["planned"]})})
    return out
