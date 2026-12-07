"""Grouping shipments, and read-only share links for buyers.

A share link is a long random code in a URL (/s/<code>). Whoever holds the link can see the shipment(s) it covers, nothing else,
and no login is needed. Treat it like a password. A link can expire and can be switched off at any time.

What the public page shows is built from a short allow-list (`public_shipment`): route, status, expected arrival, vessel,
container numbers and, if the link allows it, the ship's position and the ports on the route. It never includes alerts,
notes, remarks, other buyers' names, the shipping-line reference data or anything else not named there.

Groups: shipments are grouped by a group/order name you type on the shipment, or by destination. A group link is
resolved when it is opened, so a shipment added to the group later appears on the same link.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from .actions import ActionError
from .db import iso, parse

GROUP_BY = {"group_name": "Group / order", "pod": "Destination"}
NOT_VALID = "This link is not valid or has expired."


# ---------- grouping ----------

def _gvalue(b: dict, by: str) -> str:
    return (b.get(by) or "").strip()


def groups(conn, by: str, now: Optional[datetime] = None) -> List[Dict]:
    """Groups of open and closed shipments by `by`, with counts and the arrival window."""
    if by not in GROUP_BY:
        raise ActionError("Group by group_name or pod")
    now = now or datetime.now()
    res: Dict[str, Dict] = {}
    for b in conn.execute("SELECT * FROM bookings ORDER BY eta_pod"):
        b = dict(b)
        v = _gvalue(b, by)
        g = res.setdefault(v, {"by": by, "value": v, "name": v or "(not set)", "shipments": [], "containers": 0, "at_sea": 0,
                               "arrived": 0, "not_sailed": 0, "etas": []})
        n = (b["n_containers"] if b["n_containers"] is not None else 1)
        g["shipments"].append({"id": b["id"], "booking_no": b["booking_no"], "liner": b["liner"], "pol": b["pol"], "pod": b["pod"],
                               "status": b["status"], "eta": b["eta_pod"], "containers": n, "closed": bool(b["closed"])})
        g["containers"] += n
        st = b["status"] or ""
        if st in ("Mid Sea", "Transshipment"):
            g["at_sea"] += n
        elif st in ("At POD", "Delivered"):
            g["arrived"] += n
        else:
            g["not_sailed"] += n
        if b["eta_pod"] and not b["closed"]:
            g["etas"].append(b["eta_pod"])
    out = []
    for g in res.values():
        etas = sorted(g.pop("etas"))
        g["first_eta"], g["last_eta"] = (etas[0], etas[-1]) if etas else (None, None)
        out.append(g)
    return sorted(out, key=lambda g: (g["value"] == "", -g["containers"], g["name"].lower()))


# ---------- links ----------

def create(conn, kind: str, booking_id: Optional[int] = None, group_by: Optional[str] = None, group_value: Optional[str] = None,
           label: str = "", days: Optional[int] = 30, show_map: bool = True, now: Optional[datetime] = None) -> Dict:
    now = now or datetime.now()
    if kind == "booking":
        b = conn.execute("SELECT booking_no FROM bookings WHERE id=?", (booking_id,)).fetchone()
        if not b:
            raise ActionError("Shipment not found")
        label = (label or "").strip() or "Shipment " + b["booking_no"]
        group_by = group_value = None
    elif kind == "group":
        if group_by not in GROUP_BY:
            raise ActionError("Group by group_name or pod")
        group_value = (group_value or "").strip()
        if not group_value:
            raise ActionError("This group has no name yet, so it cannot be shared. Set a group name on its shipments first.")
        if not conn.execute("SELECT 1 FROM bookings WHERE %s=? LIMIT 1" % group_by, (group_value,)).fetchone():
            raise ActionError("No shipment is in that group")
        label = (label or "").strip() or "%s: %s" % (GROUP_BY[group_by], group_value)
        booking_id = None
    else:
        raise ActionError("Share a shipment or a group")
    if days is not None:
        try:
            days = int(days)
        except (TypeError, ValueError):
            raise ActionError("Expiry must be a number of days")
        if not 1 <= days <= 365:
            raise ActionError("Expiry must be between 1 and 365 days, or never")
    token = secrets.token_urlsafe(24)                      # 192 bits, not guessable
    cur = conn.execute(
        "INSERT INTO shares(token, kind, booking_id, group_by, group_value, label, show_map, created_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (token, kind, booking_id, group_by, group_value, label[:120], 1 if show_map else 0, iso(now),
         iso(now + timedelta(days=days)) if days else None))
    conn.commit()
    return get(conn, cur.lastrowid, now)


def _state(r: dict, now: datetime) -> str:
    if r["revoked_at"]:
        return "revoked"
    exp = parse(r["expires_at"])
    return "expired" if exp and exp <= now else "active"


def get(conn, sid: int, now: Optional[datetime] = None) -> Dict:
    r = conn.execute("SELECT * FROM shares WHERE id=?", (sid,)).fetchone()
    if not r:
        raise ActionError("Link not found")
    r = dict(r)
    r["state"] = _state(r, now or datetime.now())
    return r


def list_all(conn, now: Optional[datetime] = None, booking_id: Optional[int] = None) -> List[Dict]:
    now = now or datetime.now()
    q, a = "SELECT * FROM shares", ()
    if booking_id is not None:
        q, a = q + " WHERE booking_id=?", (booking_id,)
    out = []
    for r in conn.execute(q + " ORDER BY id DESC", a):
        r = dict(r)
        r["state"] = _state(r, now)
        out.append(r)
    return out


def revoke(conn, sid: int, now: Optional[datetime] = None) -> None:
    n = conn.execute("UPDATE shares SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (iso(now or datetime.now()), sid)).rowcount
    if not n and not conn.execute("SELECT 1 FROM shares WHERE id=?", (sid,)).fetchone():
        raise ActionError("Link not found")
    conn.commit()


# ---------- what the buyer sees ----------

def public_shipment(conn, b: dict, show_map: bool, now: datetime) -> Dict:
    """One shipment as the buyer sees it. Built from an allow-list: add a field here only if the buyer should see it."""
    from .geo import _stops
    from .legs import best_eta
    evs = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=? ORDER BY ts", (b["id"],))]
    v = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                     (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
    v = dict(v) if v else None
    best = best_eta(b, v, now)
    stops = []
    for s in _stops(evs):
        real = [e for e in evs if (e["locode"] or e["location"]) == s["key"] and not e["planned"]]
        stops.append({"name": s["name"], "lat": s["lat"] if show_map else None, "lon": s["lon"] if show_map else None,
                      "planned": s["planned"], "date": (real[0]["ts"] if real else s["first"])})
    boxes = [r["container_no"] for r in conn.execute("SELECT container_no FROM containers WHERE booking_id=? ORDER BY container_no", (b["id"],))]
    out = {"booking_no": b["booking_no"], "bl_no": b["bl_no"], "liner": b["liner"], "pol": b["pol"], "pod": b["pod"],
           "status": b["status"] or "Not started", "sailed": b["etd_pol"] if b["status"] in ("Mid Sea", "Transshipment", "At POD", "Delivered") else None,
           "eta": best["eta"], "vessel": b["vessel"], "voyage": b["voyage"], "containers": boxes, "n_containers": len(boxes) or (b["n_containers"] if b["n_containers"] is not None else 1),
           "stops": stops, "position": None, "updated": b["last_sync"]}
    if show_map and v and v.get("lat") is not None and v.get("position_ts"):
        fix = parse(v["position_ts"])
        age = (now - fix).total_seconds() / 3600 if fix else None
        if age is not None and age <= 72:
            out["position"] = {"lat": v["lat"], "lon": v["lon"], "at": v["position_ts"], "age_h": round(age, 1)}
    return out


def resolve(conn, token: str, now: Optional[datetime] = None) -> Tuple[Optional[dict], Optional[str]]:
    """(share row, None) for a working link, or (None, reason). The reason is for the log, never shown to the visitor."""
    now = now or datetime.now()
    r = conn.execute("SELECT * FROM shares WHERE token=?", (token or "",)).fetchone() if token and len(token) <= 80 else None
    if not r:
        return None, "unknown"
    r = dict(r)
    st = _state(r, now)
    return (r, None) if st == "active" else (None, st)


def public_view(conn, token: str, now: Optional[datetime] = None) -> Optional[Dict]:
    """The page data for a link, or None when the link is unknown, expired or revoked. Counts the view."""
    now = now or datetime.now()
    r, why = resolve(conn, token, now)
    if not r:
        return None
    if r["kind"] == "booking":
        rows = [dict(x) for x in conn.execute("SELECT * FROM bookings WHERE id=?", (r["booking_id"],))]
    else:
        rows = [dict(x) for x in conn.execute("SELECT * FROM bookings WHERE %s=? AND closed=0 ORDER BY eta_pod" % r["group_by"], (r["group_value"],))]
    conn.execute("UPDATE shares SET views=views+1, last_viewed_at=? WHERE id=?", (iso(now), r["id"]))
    conn.commit()
    ships = [public_shipment(conn, b, bool(r["show_map"]), now) for b in rows]
    etas = sorted(s["eta"] for s in ships if s["eta"])
    return {"title": r["label"], "kind": r["kind"], "show_map": bool(r["show_map"]), "generated": iso(now),
            "expires_at": r["expires_at"], "shipments": ships,
            "summary": {"shipments": len(ships), "containers": sum(s["n_containers"] for s in ships),
                        "at_sea": sum(s["n_containers"] for s in ships if s["status"] in ("Mid Sea", "Transshipment")),
                        "arrived": sum(s["n_containers"] for s in ships if s["status"] in ("At POD", "Delivered")),
                        "first_eta": etas[0] if etas else None, "last_eta": etas[-1] if etas else None}}
