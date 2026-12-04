"""Ships we cannot track yet because their IMO and MMSI numbers are not known.

The container vendor (TimeToCargo) names the ship but gives no numbers, and the ship-position service needs both. This lists every
ship on an open shipment that has no numbers, and saves numbers typed on the dashboard (checked first) into config.json under
"providers" -> "timetocargo" -> "vessel_ids", so they survive restarts and are used by every later sync.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Dict, List, Optional

from .actions import ActionError
from .db import iso, parse

# a ship is "tracked" when its booking has an IMO that has an MMSI stored
UNTRACKED = ("b.closed=0 AND b.vessel IS NOT NULL AND b.vessel<>'' AND COALESCE(b.status,'') NOT IN ('At POD','Delivered')"
             " AND NOT EXISTS (SELECT 1 FROM vessels v WHERE v.imo=b.vessel_imo AND v.mmsi IS NOT NULL AND v.mmsi<>'')")


def missing(conn) -> List[Dict]:
    """Ships on open shipments with no IMO/MMSI, one entry per ship name, with the shipments waiting on it."""
    out: Dict[str, Dict] = {}
    for b in conn.execute("SELECT b.booking_no, b.vessel, b.voyage, b.status, b.vessel_imo FROM bookings b WHERE " + UNTRACKED + " ORDER BY b.vessel, b.booking_no"):
        k = b["vessel"].strip().upper()
        e = out.setdefault(k, {"name": b["vessel"].strip(), "voyage": b["voyage"], "imo_hint": b["vessel_imo"], "bookings": []})
        e["bookings"].append(b["booking_no"])
    return list(out.values())


LOOKUP_FILE = "vessel_lookup.json"
SHIP_TYPES = ("container", "cargo", "feeder", "general")          # words a real cargo ship's type contains; yachts, fishing boats etc. do not


def _lookup_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), LOOKUP_FILE)


def load_lookup(db_path: str) -> Dict:
    try:
        with open(_lookup_path(db_path)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_lookup(db_path: str, d: Dict) -> None:
    with open(_lookup_path(db_path), "w") as f:
        json.dump(d, f, indent=1)


def _candidates(va, name: str, spend) -> List[Dict]:
    """Container/cargo ships called exactly `name` (ignoring spaces and punctuation), with both numbers known.
    Tries, in order: the name restricted to container ships; the name alone; the words joined by a wildcard (SINAR%PANGKALAN%SUSU), which finds names the AIS spells differently. Stops at the first that finds any."""
    want = _norm(name)
    for query, vtype in ((name, "Container Ship"), (name, None), ("%".join(name.split()), None)):
        spend()
        rows = va.search(query, vessel_type=vtype, limit=50 if vtype is None else 10)
        good = [r for r in rows if _norm(r["name"]) == want and r["imo"] and r["mmsi"] and imo_ok(r["imo"]) and len(r["mmsi"]) == 9
                and (vtype or any(w in (r["type"] or "").lower() for w in SHIP_TYPES))]
        seen, uniq = set(), []
        for r in good:
            if (r["imo"], r["mmsi"]) not in seen:
                seen.add((r["imo"], r["mmsi"]))
                uniq.append(r)
        if uniq:
            return uniq
    return []


def auto_resolve(conn, cfg: Dict, db_path: str, va, zyla=None, now: Optional[datetime] = None, budget: int = 100,
                 retry_days: int = 7, force: bool = False) -> Dict:
    """Try to fill in the numbers of every untracked ship by searching its name at VesselAPI.

    A pair is saved only when exactly ONE candidate remains AND the position service confirms it is that ship (the same check as
    typing it by hand). Anything else stays flagged with a note saying why. Each ship is tried at most once per `retry_days`
    unless `force`, and VesselAPI calls are counted against `budget` (the free plan is 150 a month)."""
    from . import vesselapi
    now = now or datetime.now()
    log = load_lookup(db_path)
    out = {"saved": [], "ambiguous": [], "not_found": [], "check_failed": [], "skipped": [], "calls": 0}

    def spend():
        if vesselapi.calls_this_month(vesselapi.load_state(db_path), now) >= budget:
            raise vesselapi.VesselApiError("monthly call budget reached (%d)" % budget)
        vesselapi.count_call(db_path, now)
        out["calls"] += 1

    for s in missing(conn):
        k = s["name"].upper()
        last = log.get(k) or {}
        if not force and last.get("at") and (now - parse(last["at"])).days < retry_days and last.get("status") != "saved":
            out["skipped"].append(s["name"])
            continue
        try:
            cands = _candidates(va, s["name"], spend)
        except Exception as e:                                   # budget or network: stop the whole run, nothing half-done
            out["error"] = str(e)
            break
        entry = {"at": iso(now), "status": "not_found", "note": "No container ship with this exact name was found. Enter the numbers by hand."}
        if len(cands) == 1:
            c = cands[0]
            try:
                r = save(conn, cfg, s["name"], c["imo"], c["mmsi"], verify=True, client=zyla)
                entry = {"at": iso(now), "status": "saved", "note": "Found automatically: IMO %s, MMSI %s%s" % (
                    c["imo"], c["mmsi"], " (confirmed as %s)" % r["confirmed_as"] if r.get("confirmed_as") else "")}
                out["saved"].append(s["name"])
            except ActionError as e:
                entry = {"at": iso(now), "status": "check_failed", "note": "A match was found (IMO %s, MMSI %s) but it did not pass the check: %s"
                         % (c["imo"], c["mmsi"], e), "candidates": cands}
                out["check_failed"].append(s["name"])
        elif len(cands) > 1:
            entry = {"at": iso(now), "status": "ambiguous", "candidates": cands,
                     "note": "%d ships share this name (%s). Choose the right one and enter its numbers." % (
                         len(cands), "; ".join("IMO %s built %s" % (c["imo"], c.get("built") or "?") for c in cands[:4]))}
            out["ambiguous"].append(s["name"])
        else:
            out["not_found"].append(s["name"])
        log[k] = entry
        _save_lookup(db_path, log)
    return out


def imo_ok(s: str) -> bool:
    """IMO numbers are 7 digits; the last is a check digit of the first six (weights 7..2)."""
    return len(s) == 7 and s.isdigit() and sum(int(d) * w for d, w in zip(s[:6], range(7, 1, -1))) % 10 == int(s[6])


def _clean(v) -> str:
    return re.sub(r"\s+", "", str(v or "")).upper().replace("IMO", "")


def _norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (name or "").upper())


def save(conn, cfg: Dict, name: str, imo: str, mmsi: str, verify: bool = True, client=None, now: Optional[datetime] = None) -> Dict:
    """Check, optionally confirm with the position service, store in config.json and apply to the shipments now."""
    name, imo, mmsi = (name or "").strip(), _clean(imo), _clean(mmsi)
    if not name:
        raise ActionError("Ship name is missing")
    if not imo_ok(imo):
        raise ActionError("That IMO number is not valid. It has 7 digits (for example 9245770); check for a typing mistake.")
    if not (len(mmsi) == 9 and mmsi.isdigit()):
        raise ActionError("The MMSI has 9 digits (for example 220164000).")
    seen = None
    if verify:
        if client is None:
            key = os.environ.get("ZYLALABS_API_KEY", "")
            if key:
                from .vesselpos import Client
                client = Client(key)
        if client is not None:
            try:
                p, _ = client.position(imo, mmsi)
            except Exception as e:
                raise ActionError("Could not confirm the numbers with the position service: %s" % e)
            if p is None:
                raise ActionError("The position service has no ship with this IMO and MMSI together. The MMSI may have changed "
                                  "(ships get a new one when they change flag); check both numbers.")
            seen = p.get("name")
            if _norm(seen) != _norm(name) and _norm(seen) not in _norm(name) and _norm(name) not in _norm(seen):
                raise ActionError("These numbers belong to a ship called '%s', not '%s'. Nothing was saved." % (seen, name))
    path = cfg.get("_path")
    if not path or os.path.basename(path) != "config.json":
        raise ActionError("No config.json to save to.")
    with open(path, encoding="utf-8") as f:
        disk = json.load(f)
    ids = disk.setdefault("providers", {}).setdefault("timetocargo", {}).setdefault("vessel_ids", {})
    ids[name.upper()] = {"imo": imo, "mmsi": mmsi}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(disk, f, indent=2)
    os.replace(tmp, path)
    cfg.setdefault("providers", {}).setdefault("timetocargo", {}).setdefault("vessel_ids", {})[name.upper()] = {"imo": imo, "mmsi": mmsi}
    conn.execute("INSERT INTO vessels(imo,name,mmsi,seen_at) VALUES (?,?,?,?) ON CONFLICT(imo) DO UPDATE SET name=excluded.name, mmsi=excluded.mmsi",
                 (imo, name.upper(), mmsi, iso(now or datetime.now())))
    n = conn.execute("UPDATE bookings SET vessel_imo=? WHERE closed=0 AND UPPER(TRIM(vessel))=?", (imo, name.upper())).rowcount
    conn.commit()
    return {"ok": True, "name": name.upper(), "imo": imo, "mmsi": mmsi, "confirmed_as": seen, "shipments": n}
