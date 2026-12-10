"""Live vessel data from the Zylalabs "Vessel Geo Tracker" API (one GET endpoint, billed per successful call).

What one call gives us (all of it is stored and used):
  AIS     position, timestamp, speed, course, heading, navigation status, draught, destination + LOCODE,
          the crew's ETA, the vendor's predicted ETA, distance remaining, sea zone, emission-control-area flag,
          ship type, call sign, dimensions (A+B length, C+D beam), and SRC = TER (terrestrial) or SAT (satellite).
  MASTER  flag, type, year built, builder, owner, manager, class society, size, tonnage, TEU.      (extradata=master)
  VOYAGE  last port, its LOCODE and country, and when the ship left it.                           (extradata=voyage)

How we save the trial/plan quota (only HTTP 200 answers count; a 404 is free; `interval` accepts 1 to 60 minutes only):
  * Terrestrial AIS is asked first with `interval=60`: free unless the ship is near a receiver with a position
    under an hour old, in which case it is the freshest data there is and we keep it.
  * Otherwise ONE paid satellite call (`sat=1`) is made. Far from land, terrestrial AIS can be days old.
  * If a paid call returns nothing newer than we already hold, that ship is polled less often (up to 4x), and
    goes back to the normal gap as soon as new data arrives.
  * Every ship is polled at most once per `min_gap_minutes`, and the gap stretches by itself when the remaining
    quota would otherwise run out before the billing period ends.
Settings (config.json):  "zylalabs": {"min_gap_minutes": 360, "reserve_calls": 25, "monthly_limit": 500}
Secret (.env):           ZYLALABS_API_KEY
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Callable, Dict, List, Optional, Tuple

from .db import iso, parse

URL = "https://zylalabs.com/api/6284/vessel+geo+tracker+api/8886/position"

NAVSTAT = {0: "Under way using engine", 1: "At anchor", 2: "Not under command", 3: "Restricted manoeuvrability",
           4: "Constrained by draught", 5: "Moored", 6: "Aground", 7: "Engaged in fishing", 8: "Under way sailing",
           11: "Towing astern", 12: "Pushing or towing alongside", 14: "AIS-SART active", 15: "Not defined"}
SHIP_TENS = {2: "Wing in ground", 3: "Fishing or special craft", 4: "High-speed craft", 5: "Special craft",
             6: "Passenger ship", 7: "Cargo ship", 8: "Tanker", 9: "Other"}


class ZylaError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


def navstat_name(code) -> Optional[str]:
    return NAVSTAT.get(code) if code is not None else None


def ship_type_name(code) -> Optional[str]:
    if code is None:
        return None
    return SHIP_TENS.get(int(code) // 10, "Other")


def _utc_to_local(s: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    """'2026-12-03 23:39:52 UTC' or '2026-12-07 20:00:00' (UTC) to (local naive iso, utc iso)."""
    if not s:
        return None, None
    s = s.replace(" UTC", "").strip()
    try:
        dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except ValueError:
        try:
            dt = datetime.strptime(s[:16], "%Y-%m-%d %H:%M")
        except ValueError:
            return None, None
    utc = dt.replace(tzinfo=timezone.utc)
    return iso(datetime.fromtimestamp(utc.timestamp())), iso(dt)


def _num(v, bad=()):
    if v is None or v in bad:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_response(body) -> Optional[Dict]:
    """The vendor's JSON (text or already decoded) to one flat dict, or None if it holds no position."""
    d = json.loads(body) if isinstance(body, (str, bytes)) else body
    if not isinstance(d, list) or not d or not isinstance(d[0], dict):
        return None
    a = d[0].get("AIS") or {}
    lat, lon = _num(a.get("LATITUDE")), _num(a.get("LONGITUDE"))
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or (lat == 0 and lon == 0):
        return None
    ts, ts_utc = _utc_to_local(a.get("TIMESTAMP"))
    if not ts:
        return None
    eta, _ = _utc_to_local(a.get("ETA"))
    eta_pred, _ = _utc_to_local(a.get("ETA_PREDICTED"))
    dims = [_num(a.get(k)) for k in ("A", "B", "C", "D")]
    m = d[0].get("MASTERDATA") or {}
    v = d[0].get("VOYAGE") or {}
    dest = (a.get("DESTINATION") or "").strip() or None
    loc = (a.get("LOCODE") or "").strip() or None
    out = {
        "imo": str(a.get("IMO") or m.get("IMO") or ""), "mmsi": str(a.get("MMSI") or ""), "name": (a.get("NAME") or "").strip() or None,
        "ts": ts, "ts_utc": ts_utc, "lat": round(lat, 5), "lon": round(lon, 5),
        "speed": _num(a.get("SPEED"), (102.3,)), "course": _num(a.get("COURSE"), (360, 360.0)),
        "heading": _num(a.get("HEADING"), (511, 511.0)),
        "navstat": int(a["NAVSTAT"]) if a.get("NAVSTAT") is not None else None,
        "src": (a.get("SRC") or "").upper() or None, "zone": a.get("ZONE"),
        "eca": int(bool(a["ECA"])) if a.get("ECA") is not None else None,
        "draught": _num(a.get("DRAUGHT")), "destination": dest, "dest_locode": loc,
        "eta_ais": eta, "eta_predicted": eta_pred, "distance_remaining": _num(a.get("DISTANCE_REMAINING")),
        "callsign": (a.get("CALLSIGN") or "").strip() or None, "ship_type": int(a["TYPE"]) if a.get("TYPE") is not None else None,
        "length_m": round(dims[0] + dims[1], 1) if dims[0] is not None and dims[1] is not None else None,
        "beam_m": round(dims[2] + dims[3], 1) if dims[2] is not None and dims[3] is not None else None,
    }
    if m:
        out["master"] = {"flag": m.get("FLAG"), "vessel_type": m.get("TYPE"), "built": m.get("BUILT"), "builder": m.get("BUILDER"),
                         "owner": m.get("OWNER"), "manager": m.get("MANAGER"), "class_society": m.get("CLASS"),
                         "length_m": _num(m.get("LENGTH")), "beam_m": _num(m.get("BEAM")), "max_draught": _num(m.get("MAXDRAUGHT")),
                         "gt": m.get("GT"), "nt": m.get("NT"), "dwt": m.get("DWT"), "teu": m.get("TEU")}
    if v:
        dep, _ = _utc_to_local(v.get("DEPARTURE"))
        out["voyage"] = {"last_port": v.get("LASTPORT"), "last_port_locode": v.get("LOCODE"),
                         "last_port_country": v.get("LASTCOUNTRY"), "last_departed": dep}
    return out


class Client:
    def __init__(self, api_key: str, timeout: float = 40.0):
        self.key = api_key
        self.timeout = timeout

    def position(self, imo: str, mmsi: str, sat: Optional[int] = None, interval: Optional[int] = None,
                 extradata: str = "voyage,master") -> Tuple[Optional[Dict], Dict]:
        """(parsed position or None, quota headers). None means 'nothing newer than `interval` minutes' (free)."""
        q = {"imo": imo, "mmsi": mmsi}
        if sat is not None:
            q["sat"] = str(int(sat))
        if interval:
            q["interval"] = str(int(interval))
        if extradata:
            q["extradata"] = extradata
        req = urllib.request.Request(URL + "?" + urllib.parse.urlencode(q, safe=","),
                                     headers={"Authorization": "Bearer " + self.key})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body, headers = r.read().decode("utf-8", "replace"), r.headers
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None, {}
            try:
                detail = e.read().decode("utf-8", "replace")
            except Exception:
                detail = ""
            if e.code == 429 and "trial" in detail.lower():
                raise ZylaError("the Zylalabs TRIAL call allowance is used up - upgrade the plan to continue (HTTP 429)", e.code)
            msg = {401: "the API key was rejected", 403: "the plan does not allow this call or the quota is used up",
                   429: "rate limit reached"}.get(e.code, "vendor error")
            raise ZylaError("%s (HTTP %d)" % (msg, e.code), e.code)
        except (urllib.error.URLError, OSError) as e:
            raise ZylaError("network problem: %s" % e)
        quota = {k: headers.get(h) for k, h in (("used", "x-zyla-api-calls-monthly-used"),
                                                ("remaining", "x-zyla-api-calls-monthly-remaining"),
                                                ("limit", "x-zyla-api-calls-monthly-limit"))}
        return parse_response(body), quota


# ---------------------------------------------------------------- storage

def store(conn, p: Dict, now: datetime) -> bool:
    """Save a position in the history and refresh the vessel's current row. True if it was new."""
    if not p.get("imo"):
        return False
    if p.get("destination"):                            # the crew's free text, read as one port code and name
        from .destinations import read
        d = read(conn, p["destination"], p.get("dest_locode"))
        p["dest_locode"], p["dest_name"] = d["code"] or p.get("dest_locode"), d["name"]
    cur = conn.execute(
        "INSERT OR IGNORE INTO vessel_positions(imo,ts,ts_utc,lat,lon,speed_knots,course,heading,navstat,src,zone,eca,draught,"
        "destination,dest_locode,eta_ais,eta_predicted,distance_remaining,fetched_at,provider) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (p["imo"], p["ts"], p["ts_utc"], p["lat"], p["lon"], p["speed"], p["course"], p["heading"], p["navstat"], p["src"], p["zone"],
         p["eca"], p["draught"], p["destination"], p["dest_locode"], p["eta_ais"], p["eta_predicted"], p["distance_remaining"], iso(now),
         p.get("provider", "zylalabs")))
    new = cur.rowcount > 0
    row = conn.execute("SELECT position_ts FROM vessels WHERE imo=?", (p["imo"],)).fetchone()
    if row is None:
        conn.execute("INSERT INTO vessels(imo,name,mmsi,seen_at) VALUES (?,?,?,?)", (p["imo"], p["name"], p["mmsi"], iso(now)))
        row = {"position_ts": None}
    if not row["position_ts"] or p["ts"] >= row["position_ts"]:
        conn.execute(
            "UPDATE vessels SET lat=?, lon=?, speed_knots=?, heading=?, position_ts=?, course=?, navstat=?, pos_src=?, zone=?, eca=?,"
            " draught=?, destination=?, dest_locode=?, eta_ais=?, eta_predicted=?, distance_remaining=?, callsign=COALESCE(?,callsign),"
            " ship_type=COALESCE(?,ship_type), length_m=COALESCE(?,length_m), beam_m=COALESCE(?,beam_m), checked_at=?, pos_provider=?, dest_name=? WHERE imo=?",
            (p["lat"], p["lon"], p["speed"], p["heading"], p["ts"], p["course"], p["navstat"], p["src"], p["zone"], p["eca"],
             p["draught"], p["destination"], p["dest_locode"], p["eta_ais"], p["eta_predicted"], p["distance_remaining"],
             p["callsign"], p["ship_type"], p["length_m"], p["beam_m"], iso(now), p.get("provider", "zylalabs"), p.get("dest_name"), p["imo"]))
    m = p.get("master")
    if m:
        conn.execute("UPDATE vessels SET flag=?, vessel_type=?, built=?, builder=?, owner=?, manager=?, class_society=?, max_draught=?,"
                     " gt=?, nt=?, dwt=?, teu=?, length_m=COALESCE(?,length_m), beam_m=COALESCE(?,beam_m), master_at=? WHERE imo=?",
                     (m["flag"], m["vessel_type"], m["built"], m["builder"], m["owner"], m["manager"], m["class_society"], m["max_draught"],
                      m["gt"], m["nt"], m["dwt"], m["teu"], m["length_m"], m["beam_m"], iso(now), p["imo"]))
    v = p.get("voyage")
    if v:
        conn.execute("UPDATE vessels SET last_port=COALESCE(?,last_port), last_port_locode=COALESCE(?,last_port_locode),"
                     " last_port_country=COALESCE(?,last_port_country), last_departed=COALESCE(?,last_departed) WHERE imo=?",
                     (v["last_port"], v["last_port_locode"], v["last_port_country"], v["last_departed"], p["imo"]))
    conn.commit()
    return new


# ---------------------------------------------------------------- budget and polling

def _state_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "zyla_state.json")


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


def active_vessels(conn) -> List[Dict]:
    """Ships carrying open bookings that have not reached the destination, with both IMO and MMSI known."""
    rows = conn.execute(
        "SELECT DISTINCT v.* FROM vessels v JOIN bookings b ON (b.vessel_imo = v.imo OR b.vessel = v.name) "
        "WHERE b.closed=0 AND COALESCE(b.status,'') NOT IN ('Delivered','At POD') "
        "AND v.imo != '' AND v.mmsi IS NOT NULL AND v.mmsi != ''").fetchall()
    return [dict(r) for r in rows]


def min_gap_minutes(st: Dict, n_active: int, now: datetime, cfg: Dict) -> float:
    """Minutes between polls of one ship. At least `min_gap_minutes`; longer when the quota would run short."""
    gap = float(cfg.get("min_gap_minutes", 360))
    remaining = st.get("remaining")
    if remaining is None or n_active == 0:
        return gap
    spare = max(0, int(remaining) - int(cfg.get("reserve_calls", 25)))
    end = parse(st.get("period_end")) or (now + timedelta(days=30))
    days_left = max(1.0, (end - now).total_seconds() / 86400)
    per_day = spare / days_left                      # calls we can still afford per day, all ships together
    if per_day <= 0:
        return 1e9
    polls_per_ship_day = per_day / (n_active * 1.3)  # 1.3 = some polls cost a second paid call
    return max(gap, 1440.0 / polls_per_ship_day)


def poll_vessel(conn, client: Client, v: Dict, now: datetime, st: Dict, log: Callable[[str], None] = print) -> Dict:
    """One poll of one ship. Returns {"new": positions stored, "paid": paid calls made}."""
    out = {"new": 0, "paid": 0}

    def note(quota):
        if quota.get("remaining") is not None:
            st["remaining"], st["limit"], st["used"] = int(quota["remaining"]), quota.get("limit"), quota.get("used")
            st.setdefault("period_start", iso(now))
            st.setdefault("period_end", iso(now + timedelta(days=30)))

    pos, quota = client.position(v["imo"], v["mmsi"], sat=0, interval=60)       # free 404 unless it is fresh
    if pos:
        out["paid"] += 1
        note(quota)
    else:
        pos, quota = client.position(v["imo"], v["mmsi"], sat=1)                # one paid satellite call
        if pos:
            out["paid"] += 1
            note(quota)
    if pos and store(conn, pos, now):
        out["new"] = 1
        log("vessel %s: new %s position %s (%s)" % (v["name"], pos["src"], pos["ts"], pos["zone"]))
    return out


def poll_all(conn, db_path: str, cfg: Dict, now: Optional[datetime] = None, force: bool = False,
             log: Callable[[str], None] = print) -> Dict:
    now = now or datetime.now()
    dd = None
    if os.environ.get("DATADOCKED_API_KEY"):            # main source: Data Docked, all due ships in one bulk call
        from . import datadocked
        try:
            dd = datadocked.poll_all(conn, db_path, cfg, now, force=force, log=log)
        except Exception as e:                           # never let it stop the Zylalabs backup
            dd = {"error": str(e)}
    key = os.environ.get("ZYLALABS_API_KEY", "")
    if not key:
        vessel_only_sync(conn, now)
        return {"datadocked": dd} if dd else {"skipped": "no vessel data source is set (DATADOCKED_API_KEY or ZYLALABS_API_KEY)"}
    zc = cfg.get("zylalabs") or {}
    st = load_state(db_path)
    if st.get("blocked"):
        vessel_only_sync(conn, now)
        return {"datadocked": dd, "zylalabs": "stopped after: %s" % st["blocked"]} if dd else \
            {"skipped": "stopped after: %s. Fix the cause, then delete data/zyla_state.json's 'blocked' entry." % st["blocked"]}
    ships = active_vessels(conn)
    from .datadocked import settings as dd_settings
    dd_live = bool(dd) and not any(k in dd for k in ("skipped", "error", "errors")) and \
        (dd.get("credits") or 0) > int(dd_settings(cfg)["reserve_credits"])      # on a trial or out of credits: Zylalabs stays main
    if dd_live:
        # Zylalabs is only the satellite backup now: ships no coastal receiver has seen for `backup_after_hours`
        limit = now - timedelta(hours=float(zc.get("backup_after_hours", 72)))
        ships = [v for v in (dict(r) for r in (conn.execute("SELECT * FROM vessels WHERE imo=?", (x["imo"],)).fetchone() for x in ships)) if v]
        ships = [v for v in ships if not parse(v.get("position_ts")) or parse(v["position_ts"]) < limit]
    gap = min_gap_minutes(st, len(ships), now, zc)
    last = st.setdefault("last_poll", {})
    streak = st.setdefault("no_news", {})              # polls in a row that brought nothing new, per ship
    client = Client(key)
    res = {"vessels": len(ships), "polled": 0, "new_positions": 0, "gap_minutes": round(gap), "remaining": st.get("remaining")}
    if dd is not None:
        res["datadocked"] = dd
    for v in ships:
        t = parse(last.get(v["imo"]))
        # quiet ships wait longer, but never past `max_gap_minutes` (default 2 days) unless the quota forces it
        own_gap = max(gap, min(gap * min(4, 1 + int(streak.get(v["imo"], 0))), float(zc.get("max_gap_minutes", 2880))))
        if not force and t and (now - t).total_seconds() / 60 < own_gap:
            continue
        if st.get("remaining") is not None and st["remaining"] <= int(zc.get("reserve_calls", 25)) and not force:
            res["skipped"] = "quota reserve reached"
            break
        try:
            r = poll_vessel(conn, client, v, now, st, log)
            res["new_positions"] += r["new"]
            res["paid_calls"] = res.get("paid_calls", 0) + r["paid"]
            streak[v["imo"]] = 0 if r["new"] else int(streak.get(v["imo"], 0)) + 1
            res["polled"] += 1
            last[v["imo"]] = iso(now)
        except ZylaError as e:
            log("vessel %s: %s" % (v["name"], e))
            res.setdefault("errors", []).append("%s: %s" % (v["name"], e))
            if e.status in (401, 403):                # do not keep calling with a bad key or an exhausted plan
                st["blocked"] = "%s: %s" % (iso(now), e)
                break
    st["remaining"] = st.get("remaining")
    save_state(db_path, st)
    res["remaining"] = st.get("remaining")
    vessel_only_sync(conn, now)
    return res


# ---------------------------------------------------------------- vessel-only shipments: the ship's AIS is the whole story

def _port(conn, locode: Optional[str], name: Optional[str]):
    """(display name, locode, lat, lon) for a port the ship reports, from our port list when we know it."""
    from .legs import ais_locode, PORT_XY
    code = (locode or "").upper() or ais_locode({"destination": name}) or None
    if not code and name:                              # "JP MUR OFF", "JP THS": country + port written apart
        import re
        m = re.match(r"^\s*([A-Z]{2})\s+([A-Z]{3})\b", name.upper())
        code = m.group(1) + m.group(2) if m else None
    row = conn.execute("SELECT name, lat, lon FROM ports WHERE locode=?", (code,)).fetchone() if code else None
    if row and row["name"]:
        return row["name"], code, row["lat"], row["lon"]
    from .db import PORT_XY as XY2
    from .destinations import name_of
    xy = PORT_XY.get(code) or XY2.get(code) if code else None
    nice = name_of(conn, code)
    return (nice.split(",")[0] if nice else (name or code)), code, (xy[0] if xy else None), (xy[1] if xy else None)


def vessel_only_sync(conn, now: Optional[datetime] = None) -> int:
    """For shipments that are only a ship (no booking): route, ETA and events from the ship's own AIS and voyage data.

    Loading port = the port the ship last left (with the time it left), destination = where its AIS says it is heading,
    ETA = the position service's predicted ETA, else the crew's AIS ETA. Ports the user typed in are kept.
    """
    now = now or datetime.now()
    n = 0
    for b in conn.execute("SELECT * FROM bookings WHERE scac='VSSL' AND closed=0").fetchall():
        v = conn.execute("SELECT * FROM vessels WHERE imo=?", (b["vessel_imo"],)).fetchone()
        if not v:
            continue
        dest, dcode, dlat, dlon = _port(conn, v["dest_locode"], v["destination"])
        last, lcode, llat, llon = _port(conn, v["last_port_locode"], v["last_port"])
        eta = v["eta_predicted"] or v["eta_ais"]
        if eta and eta != b["eta_pod"]:
            conn.execute("INSERT INTO eta_history(booking_id, seen_at, eta_pod, etd_pol) VALUES (?,?,?,?)", (b["id"], iso(now), eta, v["last_departed"]))
        user = b["remark2"] == "ports:user"         # ports typed in by the user are never overwritten
        if not user:
            conn.execute("UPDATE bookings SET pol=COALESCE(?,pol), pol_locode=COALESCE(?,pol_locode), pod=COALESCE(?,pod), pod_locode=COALESCE(?,pod_locode) WHERE id=?",
                         (last, lcode, dest, dcode, b["id"]))
        conn.execute("UPDATE bookings SET pol=COALESCE(pol,?), pol_locode=COALESCE(pol_locode,?), pod=COALESCE(pod,?), pod_locode=COALESCE(pod_locode,?),"
                     " eta_pod=COALESCE(?,eta_pod), eta_pod_original=COALESCE(eta_pod_original,?), etd_pol=COALESCE(?,etd_pol),"
                     " last_sync=?, updated_at=? WHERE id=?",
                     (last, lcode, dest, dcode, eta, eta, v["last_departed"], iso(now), iso(now), b["id"]))
        conn.execute("DELETE FROM events WHERE booking_id=? AND source='ais' AND planned=1", (b["id"],))   # the plan is replaced each time
        rows = []
        if v["last_departed"] and last:
            rows.append(("DEPARTED_POL", last, lcode, llat, llon, v["last_departed"], 0, "Ship left %s (from its voyage data)" % last))
        if v["position_ts"]:
            rows.append(("OTHER", v["zone"] or "At sea", None, v["lat"], v["lon"], v["position_ts"], 0,
                         "AIS position, %s kn%s" % (v["speed_knots"] if v["speed_knots"] is not None else "?", (", heading for " + v["destination"]) if v["destination"] else "")))
        if eta and dest:
            rows.append(("ARRIVED_POD", dest, dcode, dlat, dlon, eta, 1, "Expected arrival (ship's ETA)"))
        for typ, loc, code, la, lo, ts, planned, det in rows:
            conn.execute("INSERT OR IGNORE INTO events(booking_id, container_no, source, type, location, ts, planned, detail, vessel, locode, lat, lon)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (b["id"], "", "ais", typ, loc or "", ts, planned, det, b["vessel"], code, la, lo))
        n += 1
    conn.commit()
    return n


# ---------------------------------------------------------------- AIS confirms a departure the vendor has not reported

def confirm_departures(conn, now: Optional[datetime] = None, log: Callable[[str], None] = print) -> int:
    """Many lines never send a 'departed' event for a transshipment hub. The ship's voyage data (last port and
    when it left) can confirm it: if the last port is the port where a box was loaded and the ship left after
    the loading, we record that departure (source 'ais', so a vendor sync never deletes it)."""
    now = now or datetime.now()
    added = 0
    for b in conn.execute("SELECT * FROM bookings WHERE closed=0").fetchall():
        v = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                         (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
        if not v or not v["last_port_locode"] or not v["last_departed"]:
            continue
        left = parse(v["last_departed"])
        events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=? AND planned=0 ORDER BY ts", (b["id"],))]
        for load_t, dep_t in (("LOADED_TS", "DEPARTED_TS"), ("LOADED_POL", "DEPARTED_POL")):
            for box in {e["container_no"] for e in events if e["container_no"]}:
                mine = [e for e in events if e["container_no"] == box]
                loads = [e for e in mine if e["type"] == load_t and (e["locode"] or "") == v["last_port_locode"]]
                if not loads:
                    continue
                loaded_at = parse(loads[-1]["ts"])
                if loaded_at is None or left is None or left < loaded_at:
                    continue
                if any(e["type"] == dep_t and parse(e["ts"]) and parse(e["ts"]) >= loaded_at for e in mine):
                    continue                              # the vendor already reported it
                cur = conn.execute(
                    "INSERT OR IGNORE INTO events(booking_id, container_no, source, type, location, ts, planned, detail, locode, lat, lon, vessel)"
                    " VALUES (?,?,?,?,?,?,0,?,?,?,?,?)",
                    (b["id"], box, "ais", dep_t, loads[-1]["location"], iso(left),
                     "Confirmed by the ship's own AIS voyage data (the line has not reported it)", loads[-1]["locode"],
                     loads[-1]["lat"], loads[-1]["lon"], v["name"]))
                added += cur.rowcount
        if added:
            from .ingest import derive_state
            evs = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
            state = derive_state(evs)
            if state and state != b["status"]:
                conn.execute("UPDATE bookings SET status=?, status_source='ais' WHERE id=?", (state, b["id"]))
                log("booking %s: status %s -> %s (departure confirmed by AIS)" % (b["booking_no"], b["status"], state))
    conn.commit()
    return added
