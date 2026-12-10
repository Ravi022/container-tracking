"""Ship positions from Data Docked (https://datadocked.com), the main source of live positions.

The plan in use is terrestrial AIS only: ships near a coast or a port are seen (often within the hour); a ship far out at
sea keeps its last coastal fix until it comes back into range. Every position costs 1 credit, whatever its source.

How credits are spent (one bulk call asks for up to 50 ships, 1 credit per ship):
  * near a port (slow, anchored, moored, or within `near_port_nm` of where it is heading): every `near_port_hours`
  * normal: every `normal_hours`
  * not seen by a coastal receiver on the last check (far out at sea): every `far_hours`, since asking more often
    would only return the same old position
  * all gaps stretch by themselves if the credits left would not last to the end of the plan period, and polling
    stops at `reserve_credits` (also for the Refresh vessels button). Below it, Zylalabs stays the main source.
Settings (config.json):  "datadocked": {"near_port_hours": 3, "normal_hours": 6, "far_hours": 12, "near_port_nm": 250,
                                        "reserve_credits": 100, "period_days": 30}
Secret (.env):           DATADOCKED_API_KEY
"""
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from .db import iso, parse

BASE = "https://datadocked.com/api/vessels_operations"
DEFAULTS = {"near_port_hours": 3, "normal_hours": 6, "far_hours": 12, "near_port_nm": 250, "reserve_credits": 100, "period_days": 30}
NAV = {"underwayusingengine": 0, "atanchor": 1, "notundercommand": 2, "restrictedmanoeuvrability": 3, "restrictedmaneuverability": 3,
       "constrainedbyherdraught": 4, "constrainedbydraught": 4, "moored": 5, "aground": 6, "engagedinfishing": 7, "underwaysailing": 8}


class DDError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


class Client:
    def __init__(self, api_key: str, timeout: float = 90.0):
        self.key = api_key
        self.timeout = timeout

    def get(self, path: str, params: Optional[Dict] = None):
        url = BASE + path + ("?" + urllib.parse.urlencode(params, safe=",") if params else "")
        req = urllib.request.Request(url, headers={"x-api-key": self.key, "Accept": "application/json", "User-Agent": "rashmi-tracker/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace") or "null")
        except urllib.error.HTTPError as e:
            msg = {401: "the API key was rejected", 403: "out of credits or not allowed on this plan", 404: "not found",
                   429: "rate limit reached"}.get(e.code, "vendor error")
            raise DDError("%s (HTTP %d)" % (msg, e.code), e.code)
        except (urllib.error.URLError, OSError, ValueError) as e:
            raise DDError("network problem: %s" % e)

    def credits(self) -> Optional[int]:
        """Credits left (this call is free)."""
        d = self.get("/my-credits")
        d = d.get("detail", d) if isinstance(d, dict) else d
        if isinstance(d, dict):
            d = d.get("credits")
        m = re.search(r"\d+", str(d)) if d is not None else None
        return int(m.group(0)) if m else None

    def locations(self, ids: List[str]) -> List[Dict]:
        """Latest position of up to 50 ships (IMO or MMSI). 1 credit per ship found."""
        if not ids:
            return []
        d = self.get("/get-vessels-location-bulk-search", {"imo_or_mmsi": ",".join(ids[:50])})
        d = d.get("detail", d) if isinstance(d, dict) and isinstance(d.get("detail"), dict) else d
        return [r for r in ((d or {}).get("results") or []) if isinstance(r, dict)]

    def ids(self, imo_or_mmsi: str) -> List[Dict]:
        """Ships registered with this IMO or MMSI (free, no credit): each {name, imo, mmsi}."""
        d = self.get("/vessels-by-imo-or-mmsi", {"imo_or_mmsi": imo_or_mmsi})
        d = d.get("detail", d) if isinstance(d, dict) and isinstance(d.get("detail"), dict) else d
        return [r for r in ((d or {}).get("vessels") or []) if isinstance(r, dict)]

    def by_name(self, name: str) -> List[Dict]:
        """Ships called `name` (1 credit): each {name, imo, mmsi, country, type, callsign, typespecific}."""
        d = self.get("/vessels-by-vessel-name", {"name": "_".join(name.split())})
        d = d.get("detail", d) if isinstance(d, dict) and isinstance(d.get("detail"), dict) else d
        return [r for r in ((d or {}).get("items") or []) if isinstance(r, dict)]

    def location(self, imo_or_mmsi: str) -> Optional[Dict]:
        d = self.get("/get-vessel-location", {"imo_or_mmsi": imo_or_mmsi})
        d = d.get("detail", d) if isinstance(d, dict) and isinstance(d.get("detail"), dict) else d
        return d if isinstance(d, dict) else None


# ---------------------------------------------------------------- parsing

def _time(s) -> Tuple[Optional[str], Optional[str]]:
    """'Dec 10, 2026 08:00 UTC' to (local naive iso, utc iso)."""
    if not s or not isinstance(s, str):
        return None, None
    s = s.replace("UTC", "").strip()
    for f in ("%b %d, %Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(s[:19].strip(), f)
            break
        except ValueError:
            continue
    else:
        return None, None
    utc = dt.replace(tzinfo=timezone.utc)
    return iso(datetime.fromtimestamp(utc.timestamp())), iso(dt)


def _num(v) -> Optional[float]:
    m = re.search(r"-?\d+(?:\.\d+)?", str(v)) if v not in (None, "", "-") else None
    return float(m.group(0)) if m else None


def parse_location(r: Dict) -> Optional[Dict]:
    """One Data Docked location to the same shape vesselpos.store() saves (src TER/SAT, provider 'datadocked')."""
    lat, lon = _num(r.get("latitude")), _num(r.get("longitude"))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    ts, ts_utc = _time(r.get("positionReceived")) if r.get("positionReceived") else _time(r.get("updateTime"))
    if not ts:
        return None
    eta, _ = _time(r.get("etaUtc"))
    dep, _ = _time(r.get("atdUtc"))
    nav = re.sub(r"[^a-z]", "", str(r.get("navigationalStatus") or "").lower())
    speed = _num(r.get("speed"))
    course = _num(r.get("course"))
    heading = _num(r.get("heading"))
    src = "SAT" if "sat" in str(r.get("dataSource") or "").lower() else "TER"
    clean = lambda x: (str(x).strip() or None) if x not in (None, "-") else None
    return {
        "imo": str(r.get("imo") or "").strip(), "mmsi": str(r.get("mmsi") or "").strip(), "name": clean(r.get("name")),
        "ts": ts, "ts_utc": ts_utc, "lat": round(lat, 5), "lon": round(lon, 5),
        "speed": speed if speed is None or speed < 102 else None, "course": course if course is None or course < 360 else None,
        "heading": heading if heading is None or heading < 360 else None, "navstat": NAV.get(nav),
        "src": src, "provider": "datadocked", "zone": None, "eca": None,
        "draught": _num(r.get("draught")), "destination": clean(r.get("destination")),
        "dest_locode": clean(r.get("unlocodeDestination")), "eta_ais": eta, "eta_predicted": None, "distance_remaining": None,
        "callsign": clean(r.get("callsign")), "ship_type": None, "length_m": None, "beam_m": None,
        "vessel_type": clean(r.get("typeSpecific")),
        "voyage": {"last_port": clean(r.get("lastPort")), "last_port_locode": clean(r.get("unlocodeLastport")),
                   "last_port_country": None, "last_departed": dep} if (r.get("lastPort") or dep) else None,
    }


# ---------------------------------------------------------------- state and timing

def _state_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "datadocked_state.json")


def load_state(db_path: str) -> Dict:
    try:
        with open(_state_path(db_path), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(db_path: str, st: Dict) -> None:
    tmp = _state_path(db_path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, _state_path(db_path))


def settings(cfg: Dict) -> Dict:
    return dict(DEFAULTS, **((cfg or {}).get("datadocked") or {}))


def _nm(a, b) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 3440.065 * 2 * math.asin(math.sqrt(min(1.0, h)))


def _port_xy(conn, code: Optional[str]):
    if not code:
        return None
    code = code.upper().replace(" ", "")
    row = conn.execute("SELECT lat, lon FROM ports WHERE locode=? AND lat IS NOT NULL", (code,)).fetchone()
    if row:
        return row["lat"], row["lon"]
    from .db import PORT_XY
    return PORT_XY.get(code)


def ship_class(conn, v: Dict, st: Dict, now: datetime, s: Dict) -> str:
    """'near' (at or close to a port), 'far' (no coastal receiver saw it last time) or 'normal'."""
    if v.get("lat") is None:
        return "normal"
    if (v.get("navstat") in (1, 5)) or (v.get("speed_knots") is not None and v["speed_knots"] < 1.5):
        return "near"
    xy = _port_xy(conn, v.get("dest_locode"))
    if xy and _nm((v["lat"], v["lon"]), xy) <= float(s["near_port_nm"]):
        return "near"
    stale = (st.get("stale") or {}).get(v["imo"])
    return "far" if stale else "normal"


def stretch(st: Dict, n_ships: int, now: datetime, s: Dict) -> float:
    """1.0 normally; more when the credits left would not last to the end of the period at the planned rate."""
    credits = st.get("credits")
    if credits is None or n_ships == 0:
        return 1.0
    end = parse(st.get("period_end")) or (now + timedelta(days=float(s["period_days"])))
    days_left = max(1.0, (end - now).total_seconds() / 86400)
    spare = max(0, credits - int(s["reserve_credits"]))
    planned = n_ships * 24.0 / float(s["normal_hours"])        # credits a day at the normal gap
    affordable = spare / days_left
    if affordable <= 0:
        return 1e9
    return max(1.0, planned / affordable)


def _apply(conn, p: Dict, now: datetime) -> bool:
    from .vesselpos import store
    new = store(conn, p, now)
    if p.get("vessel_type"):
        conn.execute("UPDATE vessels SET vessel_type=COALESCE(vessel_type,?) WHERE imo=?", (p["vessel_type"], p["imo"]))
    conn.commit()
    return new


def poll_all(conn, db_path: str, cfg: Dict, now: Optional[datetime] = None, force: bool = False,
             log: Callable[[str], None] = print) -> Dict:
    """Ask Data Docked for every ship that is due, in bulk calls of up to 50. force=True asks for all of them now."""
    now = now or datetime.now()
    key = os.environ.get("DATADOCKED_API_KEY", "")
    if not key:
        return {"skipped": "DATADOCKED_API_KEY is not set"}
    from .vesselpos import active_vessels
    s = settings(cfg)
    st = load_state(db_path)
    if st.get("blocked") and not force:
        return {"skipped": "stopped after: %s" % st["blocked"]}
    client = Client(key)
    try:
        c = client.credits()
    except DDError as e:
        if e.status == 401:
            st["blocked"] = "%s: %s" % (iso(now), e)
            save_state(db_path, st)
        return {"skipped": "credit check failed: %s" % e}
    if c is not None:
        if st.get("credits") is not None and c > st["credits"] + 50:      # the plan renewed or credits were bought
            st["period_start"], st["period_end"] = iso(now), iso(now + timedelta(days=float(s["period_days"])))
        st["credits"] = c
        st.setdefault("period_start", iso(now))
        st.setdefault("period_end", iso(now + timedelta(days=float(s["period_days"]))))
    st.pop("blocked", None)
    ships = active_vessels(conn)
    factor = stretch(st, len(ships), now, s)
    last = st.setdefault("last_poll", {})
    gaps = {"near": float(s["near_port_hours"]), "normal": float(s["normal_hours"]), "far": float(s["far_hours"])}
    due = []
    for v in ships:
        kind = ship_class(conn, v, st, now, s)
        t = parse(last.get(v["imo"]))
        if force or not t or (now - t).total_seconds() / 3600 >= gaps[kind] * factor:
            due.append(v)
    res = {"vessels": len(ships), "due": len(due), "credits": st.get("credits"), "stretch": round(factor, 2), "new_positions": 0, "polled": 0}
    reserve = int(s["reserve_credits"])
    if st.get("credits") is not None:
        allowed = st["credits"] - reserve                 # the reserve is kept even for the Refresh vessels button
        if allowed < len(due):
            due = due[:max(0, allowed)]
            res["limited"] = "only %d credits to spare" % max(0, allowed)
    stale = st.setdefault("stale", {})
    for i in range(0, len(due), 50):
        part = due[i:i + 50]
        try:
            rows = client.locations([v["imo"] for v in part])
        except DDError as e:
            log("datadocked: %s" % e)
            res.setdefault("errors", []).append(str(e))
            if e.status in (401, 403):
                st["blocked"] = "%s: %s" % (iso(now), e)
            break
        by = {}
        for r in rows:
            for k in (str(r.get("imo") or ""), str(r.get("mmsi") or "")):
                if k:
                    by[k] = r
        for v in part:
            last[v["imo"]] = iso(now)
            res["polled"] += 1
            r = by.get(v["imo"]) or by.get(str(v.get("mmsi") or ""))
            p = parse_location(r) if r else None
            if not p:
                continue
            p["imo"] = v["imo"]
            age_h = (now - parse(p["ts"])).total_seconds() / 3600 if parse(p["ts"]) else 999
            stale[v["imo"]] = age_h > 6                      # older than the last check: no coastal receiver sees it
            if _apply(conn, p, now):
                res["new_positions"] += 1
                log("vessel %s: new Data Docked %s position %s" % (v["name"], p["src"], p["ts"]))
        res["credits_used"] = res.get("credits_used", 0) + len(part)
    if res["polled"]:
        try:
            st["credits"] = client.credits()
        except DDError:
            pass
    res["credits"] = st.get("credits")
    save_state(db_path, st)
    return res


def usable(db_path: str, cfg: Dict) -> bool:
    """A key is set and the last known credits are above the reserve (a trial or an empty plan is not used)."""
    return bool(os.environ.get("DATADOCKED_API_KEY")) and (load_state(db_path).get("credits") or 0) > int(settings(cfg)["reserve_credits"])


def poll_one(conn, db_path: str, v: Dict, now: Optional[datetime] = None) -> Dict:
    """One ship now (1 credit)."""
    now = now or datetime.now()
    client = Client(os.environ.get("DATADOCKED_API_KEY", ""))
    r = client.location(v["imo"])
    p = parse_location(r) if r else None
    st = load_state(db_path)
    st.setdefault("last_poll", {})[v["imo"]] = iso(now)
    new = False
    if p:
        p["imo"] = v["imo"]
        new = _apply(conn, p, now)
        st.setdefault("stale", {})[v["imo"]] = (now - parse(p["ts"])).total_seconds() / 3600 > 6
    try:
        st["credits"] = client.credits()
    except DDError:
        pass
    save_state(db_path, st)
    return {"new": int(new), "credits": st.get("credits")}
