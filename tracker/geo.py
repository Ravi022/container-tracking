"""Map data: ports, the sea route, and where the cargo is now.

Ship position, best source first:
  1. the last real AIS position we hold (Zylalabs Vessel Geo Tracker: satellite or terrestrial), when it is not
     older than `max_position_age_h` (default 48 h). Its age and source are always shown;
  2. otherwise an estimate from the departure time, the expected arrival and the sea route, marked "estimated".
The real track the ship has sailed comes from the positions we stored on every poll. The planned route follows a
table of sea lanes (round Sri Lanka, through Suez and so on, not over land).
"""
from __future__ import annotations

import heapq
import json
import math
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .db import iso, parse, tidy_port

# Hand-placed points in open water along the main container lanes (lat, lon).
NODES: Dict[str, Tuple[float, float]] = {
    # Bay of Bengal, India east coast, Sri Lanka
    "hooghly": (20.8, 88.9), "bob": (13.0, 86.0), "paradip": (19.6, 87.3), "vizag": (17.2, 84.0), "chennai": (13.0, 81.4),
    "sl_se": (6.0, 82.0), "sl_s": (5.4, 80.4), "sl_w": (6.6, 79.3), "comorin": (7.3, 77.2),
    # India west coast, Arabian Sea, Gulf
    "kochi": (9.6, 75.4), "mumbai": (18.6, 71.6), "mundra": (22.0, 68.6), "arab_e": (10.5, 72.0), "arab_c": (12.0, 66.0),
    "oman": (23.5, 59.6), "hormuz": (26.4, 56.8), "gulf": (27.0, 51.6),
    # Gulf of Aden, Red Sea, Suez, Mediterranean
    "aden_e": (13.5, 52.0), "aden_w": (12.5, 46.0), "bab": (12.55, 43.45), "red_s": (15.5, 41.8), "red_m": (20.5, 38.4),
    "red_n": (25.5, 35.2), "suez_s": (28.0, 33.6), "suez_bay": (29.6, 32.6), "port_said": (31.6, 32.4),
    "med_e": (33.8, 28.0), "med_c1": (34.6, 21.0), "med_c2": (35.5, 12.0), "sicily": (36.8, 12.0), "med_w1": (38.0, 8.0),
    "alger": (37.8, 3.5), "alboran": (36.0, -3.0), "gibraltar": (35.95, -5.6),
    # Atlantic, Africa west coast, Europe, North America
    "mor": (35.8, -7.0), "casa": (34.0, -8.5), "canary": (30.0, -20.0), "capev": (15.0, -22.0), "gg": (3.0, 0.0),
    "lagos": (4.2, 3.4), "angola": (-14.0, 6.0), "namib": (-29.0, 12.0), "cape": (-35.8, 19.5), "cape_e": (-36.0, 24.0),
    "lisbon": (38.5, -10.0), "biscay": (45.0, -7.0), "channel_w": (49.0, -5.5), "dover": (51.0, 1.7), "nsea": (52.2, 3.2),
    "atl_n": (38.0, -35.0), "usne": (39.5, -72.5),
    # Indian Ocean south and East Africa
    "sio": (-12.0, 62.0), "mad_s": (-30.0, 48.0), "eaf_n": (-1.0, 43.0), "eaf": (-6.5, 40.5), "moz": (-17.0, 43.0), "dur": (-30.0, 32.5),
    # South-East and East Asia
    "andaman": (7.0, 93.5), "ad_n": (12.5, 95.0), "malacca_n": (5.7, 97.0), "malacca": (3.0, 100.7), "singapore": (1.1, 104.1), "scs": (9.0, 108.5), "vn_c": (15.5, 109.8), "vn_n": (19.0, 108.0),
    "hk": (21.4, 115.4), "taiwan": (22.5, 120.5), "shanghai": (31.0, 123.5), "korea": (34.3, 129.3),
}
LANES: List[Tuple[str, ...]] = [
    ("hooghly", "paradip", "bob"), ("vizag", "bob"), ("chennai", "bob"), ("bob", "sl_se", "sl_s", "sl_w", "comorin"),
    ("chennai", "sl_se"), ("comorin", "kochi", "arab_e"), ("comorin", "arab_e", "arab_c"), ("arab_e", "mumbai", "mundra"),
    ("mumbai", "arab_c"), ("mundra", "arab_c"), ("arab_c", "oman", "hormuz", "gulf"), ("arab_c", "aden_e", "aden_w", "bab"),
    ("sl_w", "arab_c"), ("bab", "red_s", "red_m", "red_n", "suez_s", "suez_bay", "port_said"),
    ("port_said", "med_e", "med_c1", "med_c2", "sicily", "med_w1", "alger", "alboran", "gibraltar", "mor", "casa"),
    ("mor", "lisbon", "biscay", "channel_w", "dover", "nsea"), ("mor", "canary", "capev", "gg", "angola", "namib", "cape"),
    ("mor", "atl_n", "usne"), ("gg", "lagos"), ("capev", "atl_n"), ("canary", "atl_n"),
    ("sl_s", "sio", "mad_s", "cape_e", "cape"), ("sio", "eaf"), ("aden_e", "eaf_n", "eaf"), ("eaf", "moz", "dur", "cape_e"), ("mad_s", "dur"),
    ("bob", "andaman", "malacca_n", "malacca", "singapore", "scs", "hk", "taiwan", "shanghai", "korea"), ("sl_se", "andaman"),
    ("scs", "vn_c", "vn_n"), ("ad_n", "malacca_n"), ("ad_n", "bob"),
]
RED_SEA = {"bab", "red_s", "red_m", "red_n", "suez_s", "suez_bay", "port_said"}


def haversine_nm(a: Tuple[float, float], b: Tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 3440.065 * math.asin(math.sqrt(h))


def _graph(avoid_red_sea: bool):
    g: Dict[str, Dict[str, float]] = {n: {} for n in NODES}
    for lane in LANES:
        for x, y in zip(lane, lane[1:]):
            if avoid_red_sea and (x in RED_SEA or y in RED_SEA) and not (x == "port_said" and y == "med_e"):
                continue
            d = haversine_nm(NODES[x], NODES[y])
            g[x][y] = g[y][x] = d
    return g


def _nearest(pt: Tuple[float, float], g) -> str:
    live = [n for n in NODES if g[n]]
    return min(live, key=lambda n: haversine_nm(pt, NODES[n]))


def _best_start(a, t, g, k=4) -> str:
    """Among the few nearest lane points, the one that gives the shortest whole trip (nearest alone can pick a wrong lane)."""
    live = sorted((n for n in NODES if g[n]), key=lambda n: haversine_nm(a, NODES[n]))[:k]
    dist, heap = {t: 0.0}, [(0.0, t)]
    while heap:
        d, n = heapq.heappop(heap)
        if d > dist.get(n, 1e18):
            continue
        for m, w in g[n].items():
            if d + w < dist.get(m, 1e18):
                dist[m] = d + w
                heapq.heappush(heap, (d + w, m))
    ok = [n for n in live if n in dist]
    return min(ok, key=lambda n: haversine_nm(a, NODES[n]) + dist[n]) if ok else live[0]


def sea_route(a: Tuple[float, float], b: Tuple[float, float], avoid_red_sea: bool = False) -> List[Tuple[float, float]]:
    """Polyline from a to b that follows the sea lanes. Falls back to a straight line if no lane connects them."""
    g = _graph(avoid_red_sea)
    t = _nearest(b, g)
    s = _best_start(a, t, g)
    dist, prev, heap = {s: 0.0}, {}, [(0.0, s)]
    while heap:
        d, n = heapq.heappop(heap)
        if n == t:
            break
        if d > dist.get(n, 1e18):
            continue
        for m, w in g[n].items():
            if d + w < dist.get(m, 1e18):
                dist[m], prev[m] = d + w, n
                heapq.heappush(heap, (d + w, m))
    if t not in dist:
        return [a, b]
    path, n = [t], t
    while n != s:
        n = prev[n]
        path.append(n)
    pts = [NODES[n] for n in reversed(path)]
    return [a] + pts + [b] if s != t else [a, NODES[s], b]


def length_nm(pts: List[Tuple[float, float]]) -> float:
    return sum(haversine_nm(x, y) for x, y in zip(pts, pts[1:]))


def point_at(pts: List[Tuple[float, float]], frac: float) -> Tuple[Tuple[float, float], int]:
    """Point a given fraction along the polyline, and the index of the segment it falls on."""
    total = length_nm(pts)
    want, run = max(0.0, min(1.0, frac)) * total, 0.0
    for i, (x, y) in enumerate(zip(pts, pts[1:])):
        seg = haversine_nm(x, y)
        if run + seg >= want and seg > 0:
            f = (want - run) / seg
            return (x[0] + (y[0] - x[0]) * f, x[1] + (y[1] - x[1]) * f), i
        run += seg
    return pts[-1], max(0, len(pts) - 2)


def _bearing(a, b) -> float:
    la1, la2, dlo = math.radians(a[0]), math.radians(b[0]), math.radians(b[1] - a[1])
    y = math.sin(dlo) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dlo)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


# One short name per port on the map, whatever spelling the line used ("Kolkata Port Trust; Mhc", "Cat Lai Tml")
STOP_NAMES = {"INCCU": "Kolkata", "INHAL": "Haldia", "INHDA": "Haldia", "MYPKG": "Port Klang", "VNCLI": "Ho Chi Minh (Cat Lai)",
              "VNPAP": "Phuoc An", "VNCMP": "Cai Mep", "LKCMB": "Colombo", "GBSOU": "Southampton", "GHTEM": "Tema", "GHTMA": "Tema",
              "JPMUR": "Muroran"}


def _stops(events: List[dict]) -> List[dict]:
    """Ports the cargo has visited or will visit, in order, with one entry per port visit."""
    stops: List[dict] = []
    for e in sorted(events, key=lambda e: e["ts"]):
        if e["lat"] is None or e["lon"] is None or e["type"] in ("EMPTY_OUT", "EMPTY_IN", "PLANT_GATE_IN", "PLANT_DISPATCH"):
            continue                                  # empty-box depots and the plant are not port calls
        if e["type"] == "OTHER" and e.get("source") == "ais":
            continue                                  # a ship's position at sea is not a port call
        key = e["locode"] or e["location"]
        if stops and stops[-1]["key"] == key and stops[-1]["planned"] == bool(e["planned"]):
            stops[-1]["last"] = e["ts"]
            continue
        if stops and stops[-1]["key"] == key:        # same port, now actual vs planned: keep one stop
            if not e["planned"]:
                stops[-1].update(planned=False, last=e["ts"])
            continue
        stops.append({"key": key, "name": STOP_NAMES.get((e["locode"] or "").upper()) or tidy_port(e["location"]), "lat": e["lat"], "lon": e["lon"], "planned": bool(e["planned"]),
                      "first": e["ts"], "last": e["ts"], "types": []})
    for s in stops:
        s["types"] = sorted({e["type"] for e in events if (e["locode"] or e["location"]) == s["key"]})
    return stops


def _leg_ship(events: List[dict], x: dict, y: dict):
    """The ship that sails from stop x to stop y: the one it was loaded on / departed with at x, else the one it arrived on at y."""
    def pick(stop, kinds):
        for e in sorted(events, key=lambda e: e["ts"]):
            if (e["locode"] or e["location"]) == stop["key"] and stop["first"] <= e["ts"] <= stop["last"] \
                    and e["type"].split("_")[0] in kinds and (e.get("vessel") or "").strip():
                return e["vessel"].strip(), (e.get("voyage") or "").strip()
        return None
    return pick(x, ("LOADED", "DEPARTED")) or pick(y, ("ARRIVED", "DISCHARGED")) or (None, None)


def build_booking_map(b: dict, events: List[dict], vessel: Optional[dict], vendor_route: Optional[dict],
                      now: datetime, avoid_red_sea: bool = False, trail: Optional[List[dict]] = None,
                      max_position_age_h: float = 48.0) -> dict:
    stops = _stops(events)
    out = {"id": b["id"], "booking_no": b["booking_no"], "status": b["status"], "pol": b["pol"], "pod": b["pod"],
           "vessel": b["vessel"], "voyage": b["voyage"], "eta": b["eta_pod"], "stops": stops,
           "route": [], "route_done": [], "position": None, "vendor_route": vendor_route, "legs": []}
    real = _real_position(vessel, now)
    out["vessel_live"] = real
    out["trail"] = [[t["lat"], t["lon"], t["ts"], t["src"], t["speed_knots"]] for t in (trail or [])]
    if real and real["age_h"] <= max_position_age_h:
        out["position"] = dict(real, source="ais")
        if real.get("distance_remaining") is not None:
            out["position"]["nm_left"] = round(real["distance_remaining"])
    if len(stops) < 2:
        return out
    # build the legs between consecutive stops
    full: List[Tuple[float, float]] = []
    legs = []
    for x, y in zip(stops, stops[1:]):
        pts = sea_route((x["lat"], x["lon"]), (y["lat"], y["lon"]), avoid_red_sea)
        i0 = max(len(full) - 1, 0)
        # departing time of the leg = last event at x, arrival = first event at y
        vsl, voy = _leg_ship(events, x, y)
        legs.append({"from": x["name"], "to": y["name"], "pts": pts, "t0": x["last"], "t1": y["first"],
                     "done": not y["planned"], "nm": round(length_nm(pts)), "vessel": vsl, "voyage": voy})
        full += pts if not full else pts[1:]
        legs[-1]["i0"], legs[-1]["i1"] = i0, len(full) - 1     # where this leg sits in "route"
    out["route"] = [[round(p[0], 4), round(p[1], 4)] for p in full]
    out["legs"] = [{k: (v if k != "pts" else None) for k, v in l.items() if k != "pts"} for l in legs]
    now_s = iso(now)
    if out["position"] is not None:
        pass                                          # a real AIS position was found above
    elif b["status"] in ("Mid Sea", "Transshipment"):
        for i, l in enumerate(legs):
            if not l["done"]:                         # first leg not yet finished = the one in progress
                t0, t1 = parse(l["t0"]), parse(l["t1"])
                if t0 and t1 and t1 > t0 and now >= t0:
                    frac = (now - t0).total_seconds() / (t1 - t0).total_seconds()
                    (la, lo), seg = point_at(l["pts"], frac)
                    pts = l["pts"]
                    heading = _bearing(pts[seg], pts[min(seg + 1, len(pts) - 1)])
                    hrs = (t1 - t0).total_seconds() / 3600
                    out["position"] = {"lat": round(la, 4), "lon": round(lo, 4), "source": "estimated", "as_of": now_s,
                                       "progress": round(min(max(frac, 0), 1), 3), "heading": round(heading),
                                       "speed": round(length_nm(pts) / hrs, 1) if hrs else None,
                                       "leg": "%s to %s" % (l["from"], l["to"]), "nm_left": round(length_nm(pts) * (1 - min(max(frac, 0), 1)))}
                    # the part of the route already sailed
                    out["route_done"] = _done_part(legs, i, (la, lo), seg)
                break
    return out


def _real_position(v: Optional[dict], now: datetime) -> Optional[dict]:
    """The ship's last real AIS fix with everything we know about it, or None."""
    if not v or v.get("lat") is None or not v.get("position_ts"):
        return None
    ts = parse(v["position_ts"])
    if ts is None:
        return None
    return {"lat": v["lat"], "lon": v["lon"], "as_of": v["position_ts"], "age_h": round((now - ts).total_seconds() / 3600, 1),
            "src": v.get("pos_src"), "provider": v.get("pos_provider"), "speed": v.get("speed_knots"), "course": v.get("course"), "heading": v.get("heading"),
            "navstat": v.get("navstat"), "navstat_name": _navstat(v.get("navstat")), "zone": v.get("zone"), "eca": v.get("eca"),
            "draught": v.get("draught"), "max_draught": v.get("max_draught"), "destination": v.get("destination"), "dest_name": v.get("dest_name"),
            "dest_locode": v.get("dest_locode"), "eta_ais": v.get("eta_ais"), "eta_predicted": v.get("eta_predicted"),
            "distance_remaining": v.get("distance_remaining")}


def _navstat(code):
    from .vesselpos import navstat_name
    return navstat_name(code)


def _done_part(legs, leg_index, here, seg):
    pts: List[Tuple[float, float]] = []
    for j, l in enumerate(legs):
        if j < leg_index:
            pts += l["pts"] if not pts else l["pts"][1:]
        elif j == leg_index:
            part = l["pts"][:seg + 1] + [here]
            pts += part if not pts else part[1:]
            break
    return [[round(p[0], 4), round(p[1], 4)] for p in pts]


def build_map(conn, now: datetime, cfg: Optional[dict] = None) -> dict:
    avoid = bool(((cfg or {}).get("map") or {}).get("avoid_red_sea", False))
    vessels = {r["name"]: dict(r) for r in conn.execute("SELECT * FROM vessels")}
    by_imo = {v["imo"]: v for v in vessels.values()}
    max_age = float(((cfg or {}).get("map") or {}).get("max_position_age_h", 48))
    out = []
    for b in conn.execute("SELECT * FROM bookings WHERE closed=0").fetchall():
        events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
        row = conn.execute("SELECT geojson FROM routes WHERE booking_id=? LIMIT 1", (b["id"],)).fetchone()
        vendor = json.loads(row["geojson"]) if row and row["geojson"] else None
        vessel = by_imo.get(b["vessel_imo"]) or (vessels.get(b["vessel"]) if b["vessel"] else None)
        trail = []
        if vessel:
            since = iso(now - __import__("datetime").timedelta(days=45))
            trail = [dict(r) for r in conn.execute(
                "SELECT lat, lon, ts, src, speed_knots FROM vessel_positions WHERE imo=? AND ts>=? ORDER BY ts", (vessel["imo"], since))]
        m = build_booking_map(dict(b), events, vessel, vendor, now, avoid, trail, max_age)
        m["vessel_imo"] = vessel["imo"] if vessel else None
        # containers: where each one is (they can differ, e.g. one box rolled)
        boxes = []
        for c in conn.execute("SELECT * FROM containers WHERE booking_id=?", (b["id"],)):
            ce = sorted((e for e in events if e["container_no"] == c["container_no"] and not e["planned"]), key=lambda e: e["ts"])
            last = ce[-1] if ce else None
            boxes.append({"container_no": c["container_no"], "size": c["size"], "status": c["status"],
                          "last_event": last["type"] if last else None, "last_place": last["location"] if last else None,
                          "last_ts": last["ts"] if last else None})
        m["containers"] = boxes
        m["position_known"] = m["position"] is not None
        out.append(m)
    ports = [dict(r) for r in conn.execute("SELECT * FROM ports")]
    routing = conn.execute("SELECT MAX(routing_enabled) FROM bookings").fetchone()[0]
    live = any(b["position"] and b["position"]["source"] == "ais" for b in out)
    issues = {}
    for a in conn.execute("SELECT booking_id, severity, title FROM alerts WHERE status IN ('new','sent') AND rule!='arrival'"
                          " ORDER BY CASE severity WHEN 'crit' THEN 0 ELSE 1 END, created_at"):
        i = issues.setdefault(a["booking_id"], {"crit": 0, "warn": 0, "top": a["title"]})
        i["crit" if a["severity"] == "crit" else "warn"] += 1
    for b in out:
        b["issues"] = issues.get(b["id"])                # None when nothing is wrong
    return {"generated": iso(now), "bookings": out, "ports": ports, "live_vessel_positions": bool(routing) or live}
