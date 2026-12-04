"""VesselAPI (vesselapi.com) test client and a side-by-side comparison with Zylalabs.

Why: we want to know, ship by ship, whether VesselAPI (terrestrial AIS only, cheap) would show a position where Zylalabs (also
satellite AIS) does, and how old / how far apart the two positions are, before deciding which plan to keep.

The free plan allows 150 calls a month and every request counts as one call. This module counts its own calls in
data/vesselapi_state.json and refuses to go past `budget` (default 100 a month) so a mistake cannot burn the quota. It only READS: it
never writes ship positions into the dashboard, so the comparison cannot change what the CEO sees.
The key is read from the VESSELAPI_API_KEY environment variable (put it in .env) and is never printed.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Dict, List, Optional

from .db import iso, parse
from .geo import haversine_nm

BASE = "https://api.vesselapi.com/v1"


class VesselApiError(Exception):
    pass


def _state_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "vesselapi_state.json")


def load_state(db_path: str) -> Dict:
    try:
        with open(_state_path(db_path)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(db_path: str, st: Dict) -> None:
    with open(_state_path(db_path), "w") as f:
        json.dump(st, f, indent=1)


def calls_this_month(st: Dict, now: datetime) -> int:
    return int((st.get("months") or {}).get(now.strftime("%Y-%m"), 0))


class Client:
    def __init__(self, key: str, timeout: float = 40.0):
        self.key, self.timeout = key, timeout

    def get(self, path: str, params: Optional[Dict] = None):
        url = BASE + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.key, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            msg = {401: "the key was rejected", 403: "not allowed on this plan or the quota is used up", 429: "rate limit reached"}.get(e.code, "vendor error")
            raise VesselApiError("%s (HTTP %d)" % (msg, e.code))
        except (urllib.error.URLError, OSError) as e:
            raise VesselApiError("network problem: %s" % e)

    def search(self, name: str, vessel_type: Optional[str] = None, limit: int = 10) -> List[Dict]:
        """Ships whose name matches `name` (one call). Each: name, imo, mmsi, type, flag, built. imo/mmsi are '' when unknown."""
        params = {"q" if "%" in name else "filter.name": name, "pagination.limit": limit}     # % is the wildcard the API accepts in q
        if vessel_type:
            params["filter.vesselType"] = vessel_type
        d = self.get("/search/vessels", params) or {}
        return [{"name": v.get("name") or "", "imo": str(v.get("imo") or ""), "mmsi": str(v.get("mmsi") or ""),
                 "type": v.get("vessel_type") or "", "flag": v.get("country_code"), "built": v.get("year_built")}
                for v in d.get("vessels") or []]

    def position(self, imo: str) -> Optional[Dict]:
        """Latest position of one ship, flattened, or None when VesselAPI has no position for it."""
        d = self.get("/vessel/%s/position" % imo, {"filter.idType": "imo"})
        p = (d or {}).get("vesselPosition")
        if not p or p.get("latitude") is None:
            return None
        eta = (d.get("vesselEta") or {})
        return {"name": p.get("vessel_name"), "mmsi": p.get("mmsi"), "imo": p.get("imo"), "lat": p["latitude"], "lon": p["longitude"],
                "ts_utc": (p.get("timestamp") or "").replace("Z", "")[:16], "sog": p.get("sog"), "destination": eta.get("destination")}


def _utc(s: Optional[str]) -> Optional[datetime]:
    return parse(s.replace("T", "T")) if s else None


def count_call(db_path: str, now: datetime) -> None:
    st = load_state(db_path)
    st.setdefault("months", {})
    st["months"][now.strftime("%Y-%m")] = calls_this_month(st, now) + 1
    save_state(db_path, st)


def compare(conn, db_path: str, client: Client, now: Optional[datetime] = None, budget: int = 100) -> List[Dict]:
    """For every ship on an open shipment: Zylalabs' latest stored position against a fresh VesselAPI one."""
    now = now or datetime.now()
    st = load_state(db_path)
    ships = [dict(r) for r in conn.execute(
        "SELECT DISTINCT v.imo, v.name FROM vessels v JOIN bookings b ON b.vessel_imo=v.imo WHERE b.closed=0 ORDER BY v.name")]
    used = calls_this_month(st, now)
    if used + len(ships) > budget:
        raise VesselApiError("This would use %d calls and %d are already used this month (limit set to %d of the free 150)."
                             % (len(ships), used, budget))
    out = []
    for s in ships:
        z = conn.execute("SELECT ts_utc, lat, lon, src FROM vessel_positions WHERE imo=? ORDER BY ts_utc DESC LIMIT 1", (s["imo"],)).fetchone()
        row = {"name": s["name"], "imo": s["imo"],
               "zyla": dict(z) if z else None, "vesselapi": None, "error": None}
        try:
            row["vesselapi"] = client.position(s["imo"])
        except VesselApiError as e:
            row["error"] = str(e)
        st.setdefault("months", {})
        st["months"][now.strftime("%Y-%m")] = calls_this_month(st, now) + 1
        save_state(db_path, st)
        a, b = row["zyla"], row["vesselapi"]
        utc_now = datetime.utcnow()
        for k, x in (("zyla_age_h", a), ("vesselapi_age_h", b)):
            t = _utc(x["ts_utc"]) if x else None
            row[k] = round((utc_now - t).total_seconds() / 3600, 1) if t else None
        if a and b:
            ta, tb = _utc(a["ts_utc"]), _utc(b["ts_utc"])
            row["apart_nm"] = round(haversine_nm((a["lat"], a["lon"]), (b["lat"], b["lon"])))
            row["vesselapi_newer_h"] = round((tb - ta).total_seconds() / 3600, 1) if ta and tb else None
        out.append(row)
    st["last_compare"] = iso(now)
    save_state(db_path, st)
    return out


def summarize(rows: List[Dict], now: Optional[datetime] = None) -> Dict:
    now = now or datetime.utcnow()
    z = sum(1 for r in rows if r["zyla"])
    v = sum(1 for r in rows if r["vesselapi"])
    both = [r for r in rows if r["zyla"] and r["vesselapi"]]
    only_z = [r["name"] for r in rows if r["zyla"] and not r["vesselapi"]]
    only_v = [r["name"] for r in rows if r["vesselapi"] and not r["zyla"]]
    return {"ships": len(rows), "zylalabs_has_position": z, "vesselapi_has_position": v, "both": len(both),
            "only_zylalabs": only_z, "only_vesselapi": only_v}
