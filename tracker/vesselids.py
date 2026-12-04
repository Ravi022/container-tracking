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
from .db import iso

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
