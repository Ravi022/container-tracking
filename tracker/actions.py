"""Everything the dashboard can change. Each function validates its input and returns plain data."""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from typing import List, Dict, Optional

from .db import iso
from .importer import import_file, split_pod, to_date

# Only these are typed by hand. Status, ports, dates and the number of containers come from the shipping line, never from here.
EDITABLE = {"bl_no": str, "group_name": str, "remark1": str, "remark2": str}
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
THRESHOLD_LIMITS = {"plant_dwell_days": (1, 60), "plant_to_sail_days": (1, 60), "eta_slip_warn": (1, 30), "eta_slip_crit": (1, 60),
                    "hub_wait_warn": (1, 30), "hub_wait_crit": (1, 60), "stale_hours": (1, 168),
                    "free_time_warn_days": (0, 30), "arrival_notice_days": (1, 30), "arrival_alert_hour": (0, 23),
                    "arrival_radius_nm": (1, 50), "vessel_dark_hours": (6, 336), "eta_drift_warn_days": (1, 30),
                    "eta_drift_crit_days": (1, 60), "anchored_hours": (6, 240),
                    "deviation_warn_nm": (20, 2000), "deviation_crit_nm": (20, 5000), "slow_knots": (1, 15), "slow_hours": (3, 120), "zone_alerts": (0, 1),
                    "pol_wait_warn": (1, 60), "pol_wait_crit": (1, 90), "pod_wait_warn": (1, 60), "pod_wait_crit": (1, 90),
                    "congestion_wait_days": (1, 30), "congestion_ships": (1, 20), "congestion_radius_nm": (5, 200), "congestion_notice_days": (1, 30),
                    "empty_return_warn": (1, 60), "empty_return_crit": (1, 90), "escalate_hours": (1, 720)}


class ActionError(Exception):
    """A problem with what the user sent. The message is safe to show on screen."""


def _convert(kind, value):
    if value in (None, ""):
        return None
    try:
        if kind == "date":
            d = to_date(value)
            if not d:
                raise ValueError
            return iso(d)
        return kind(value)
    except (ValueError, TypeError):
        raise ActionError("'%s' is not a valid value" % value)


VESSEL_ONLY = "VSSL"      # scac of a vessel-only shipment: no booking at a line, only the ship is tracked (no vendor calls)


def add_vessel_shipment(conn, cfg: Dict, data: Dict) -> Dict:
    """Track a ship without a container booking (bulk or break-bulk cargo). The ship's AIS is the only data source."""
    from . import vesselids
    name = str(data.get("name") or "").strip().upper()
    imo, mmsi = str(data.get("imo") or "").strip(), str(data.get("mmsi") or "").strip()
    if not name:
        raise ActionError("Ship name is required")
    if conn.execute("SELECT 1 FROM bookings WHERE booking_no=?", (name,)).fetchone():
        raise ActionError("%s is already tracked" % name)
    saved = vesselids.save(conn, cfg, name, imo, mmsi, verify=bool(data.get("verify")))
    now = iso(datetime.now())
    cur = conn.execute(
        "INSERT INTO bookings(booking_no, liner, scac, pol, pod, n_containers, flow, status, status_source, vessel, vessel_imo, remark1, updated_at)"
        " VALUES (?,?,?,?,?,0,?,?,?,?,?,?,?)",
        (name, "VESSEL ONLY", VESSEL_ONLY, (data.get("pol") or "").strip() or None, (data.get("pod") or "").strip() or None,
         data.get("flow") or "Export", "Mid Sea", "ais", name, saved["imo"], "Vessel-only shipment (no booking)", now))
    if (data.get("pol") or "").strip() or (data.get("pod") or "").strip():
        conn.execute("UPDATE bookings SET remark2='ports:user' WHERE id=?", (cur.lastrowid,))
    conn.commit()
    return {"ok": True, "id": cur.lastrowid, "name": name, "imo": saved["imo"], "mmsi": saved["mmsi"]}


def parse_vessel_lines(text: str) -> List[Dict]:
    """One ship per line: any of IMO (7 digits), MMSI (9 digits) and a name, in any order, separated by spaces, commas or tabs."""
    from .vesselids import imo_ok
    out = []
    for n, line in enumerate(str(text or "").splitlines(), 1):
        raw = line.strip()
        if not raw:
            continue
        imo = mmsi = None
        words = []
        for tok in re.split(r"[\s,;\t]+", raw):
            t = tok.upper().replace("IMO", "").replace("MMSI", "").strip(":")
            if t.isdigit() and len(t) == 7 and imo is None:
                imo = t
            elif t.isdigit() and len(t) == 9 and mmsi is None:
                mmsi = t
            elif tok:
                words.append(tok)
        name = " ".join(w for w in words if not re.fullmatch(r"(?i)imo:?|mmsi:?", w)).strip().upper() or None
        err = None
        if not imo and not mmsi:
            err = "No IMO (7 digits) or MMSI (9 digits) found"
        elif imo and not imo_ok(imo):
            err = "IMO %s is not valid (check digit)" % imo
        out.append({"line": n, "text": raw, "imo": imo, "mmsi": mmsi, "name": name, "error": err})
    return out


def add_vessel_bulk(conn, cfg: Dict, text: str, lookup=None, pause: float = 1.3) -> Dict:
    """Add many vessel-only shipments. Missing name or number is fetched by `lookup(imo_or_mmsi) -> [{name, imo, mmsi}]`
    (Data Docked's free search). Each line is reported: added, already tracked, or why it was not added."""
    import time
    rows = parse_vessel_lines(text)
    if not rows:
        raise ActionError("Enter at least one ship: IMO and/or MMSI, one ship per line")
    if len(rows) > 50:
        raise ActionError("At most 50 ships at a time")
    res = []
    for i, r in enumerate(rows):
        out = {"line": r["line"], "text": r["text"], "imo": r["imo"], "mmsi": r["mmsi"], "name": r["name"]}
        if r["error"]:
            res.append(dict(out, status="error", note=r["error"]))
            continue
        if (not r["name"] or not r["imo"] or not r["mmsi"]) and lookup is not None:
            try:
                if i and pause:
                    time.sleep(pause)
                found = lookup(r["imo"] or r["mmsi"])
                pick = [f for f in found if (not r["imo"] or str(f.get("imo")) == r["imo"]) and (not r["mmsi"] or str(f.get("mmsi")) == r["mmsi"])]
                if not pick and r["imo"] and r["mmsi"]:
                    other = [f for f in found if str(f.get("imo")) == r["imo"]]
                    res.append(dict(out, status="error", note="IMO %s belongs to MMSI %s, not %s. Check the numbers." % (
                        r["imo"], ", ".join(str(f.get("mmsi")) for f in other) or "?", r["mmsi"])))
                    continue
                if len({(str(f.get("imo")), str(f.get("mmsi"))) for f in pick}) > 1:
                    res.append(dict(out, status="error", note="Several ships use this number (%s). Enter both IMO and MMSI." % "; ".join(
                        "%s IMO %s MMSI %s" % (f.get("name"), f.get("imo"), f.get("mmsi")) for f in pick[:3])))
                    continue
                if pick:
                    f = pick[0]
                    out["name"] = out["name"] or " ".join(str(f.get("name") or "").replace("_", " ").split()).upper() or None
                    out["imo"] = out["imo"] or (str(f.get("imo") or "") or None)
                    out["mmsi"] = out["mmsi"] or (str(f.get("mmsi") or "") or None)
            except Exception as e:
                out["lookup_error"] = str(e)[:120]
        if not (out["name"] and out["imo"] and out["mmsi"]):
            miss = [k for k in ("name", "imo", "mmsi") if not out[k]]
            res.append(dict(out, status="error", note="Could not find the ship's %s%s. Type it on the line." % (
                " and ".join(m.upper() if m != "name" else m for m in miss), " (" + out["lookup_error"] + ")" if out.get("lookup_error") else "")))
            continue
        try:
            got = add_vessel_shipment(conn, cfg, {"name": out["name"], "imo": out["imo"], "mmsi": out["mmsi"]})
            res.append(dict(out, status="added", id=got["id"]))
        except ActionError as e:
            res.append(dict(out, status="exists" if "already tracked" in str(e) else "error", note=str(e)))
    return {"results": res, "added": sum(1 for x in res if x["status"] == "added")}


def add_booking(conn, cfg: Dict, data: Dict) -> int:
    no = str(data.get("booking_no") or "").strip()
    if not no:
        raise ActionError("Booking number is required")
    liner = str(data.get("liner") or "").strip()
    key = re.sub(r"[^a-z0-9]", "", liner.lower())
    scac = (data.get("scac") or "").strip().upper() or cfg.get("_scac", {}).get(key)
    if liner and not scac:
        raise ActionError("Unknown shipping line '%s'. Pick one from the list or enter its 4-letter SCAC code." % liner)
    scac = scac or None                     # no line given: the tracking service detects it from the number, the sync fills it in
    port, country = split_pod(data.get("pod") or "")
    row = conn.execute("SELECT id FROM bookings WHERE booking_no=?", (no,)).fetchone()
    now = iso(datetime.now())
    if row:
        raise ActionError("Booking %s already exists" % no)
    cur = conn.execute(
        "INSERT INTO bookings(booking_no, bl_no, liner, scac, pol, pod, country, n_containers, flow, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (no, (data.get("bl_no") or "").strip() or None, liner.upper() or scac or None, scac, (data.get("pol") or "").strip() or None,
         port or None, country or None, int(data.get("n_containers") or 1), data.get("flow") or "Export", now))
    bid = cur.lastrowid
    conn.commit()
    extra = {k: data[k] for k in ("plant_gate_in", "plant_dispatch") if data.get(k) not in (None, "")}
    if extra:
        update_booking(conn, bid, extra)
    boxes = [c.strip().upper() for c in re.split(r"[,\s;]+", str(data.get("container_nos") or "")) if c.strip()]
    for c in boxes:
        conn.execute("INSERT OR IGNORE INTO containers(booking_id, container_no) VALUES (?,?)", (bid, c))
    conn.commit()
    return bid


def update_booking(conn, bid: int, data: Dict) -> None:
    if not conn.execute("SELECT 1 FROM bookings WHERE id=?", (bid,)).fetchone():
        raise ActionError("Shipment not found")
    sets, vals = [], []
    for k, v in data.items():
        if k not in EDITABLE:
            raise ActionError("'%s' cannot be edited" % k)
        val = _convert(EDITABLE[k], v)
        if k == "pod" and val:
            val, country = split_pod(val)
            sets.append("country=?")
            vals.append(country or None)
        sets.append("%s=?" % k)
        vals.append(val)
    if sets:
        conn.execute("UPDATE bookings SET %s, updated_at=? WHERE id=?" % ", ".join(sets), vals + [iso(datetime.now()), bid])
        conn.commit()


def delete_booking(conn, bid: int) -> None:
    for t in ("events", "containers", "alerts", "notes", "eta_history", "routes", "tracking_requests"):
        conn.execute("DELETE FROM %s WHERE booking_id=?" % t, (bid,))
    conn.execute("DELETE FROM bookings WHERE id=?", (bid,))
    conn.commit()


def set_closed(conn, bid: int, closed: bool) -> None:
    conn.execute("UPDATE bookings SET closed=? WHERE id=?", (int(closed), bid))
    conn.commit()


def add_note(conn, bid: int, text: str, author: str = "") -> None:
    text = (text or "").strip()
    if not text:
        raise ActionError("Write something first")
    conn.execute("INSERT INTO notes(booking_id, created_at, author, text) VALUES (?,?,?,?)", (bid, iso(datetime.now()), author or None, text[:2000]))
    conn.commit()


def ack_alert(conn, aid: int, by: str, note: str) -> None:
    n = conn.execute("UPDATE alerts SET ack_at=?, ack_by=?, ack_note=? WHERE id=?", (iso(datetime.now()), (by or "").strip() or None, (note or "").strip() or None, aid)).rowcount
    if not n:
        raise ActionError("Alert not found")
    conn.commit()


def unack_alert(conn, aid: int) -> None:
    conn.execute("UPDATE alerts SET ack_at=NULL, ack_by=NULL, ack_note=NULL WHERE id=?", (aid,))
    conn.commit()


def import_upload(conn, cfg: Dict, filename: str, raw: bytes) -> Dict:
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in (".xlsx", ".csv"):
        raise ActionError("Upload an .xlsx or .csv file")
    if len(raw) > 10_000_000:
        raise ActionError("File is too large (limit 10 MB)")
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "report" + ext)
        with open(path, "wb") as f:
            f.write(raw)
        try:
            return import_file(conn, path, cfg.get("_scac", {}))
        except ImportError:
            raise ActionError("Reading .xlsx needs the openpyxl package: pip install openpyxl")


def save_settings(cfg: Dict, data: Dict) -> None:
    """Validate, then write config.json. Secrets never go in this file (they live in .env)."""
    th = {}
    for k, v in (data.get("thresholds") or {}).items():
        if k not in THRESHOLD_LIMITS:
            raise ActionError("Unknown threshold '%s'" % k)
        lo, hi = THRESHOLD_LIMITS[k]
        try:
            n = int(v)
        except (TypeError, ValueError):
            raise ActionError("%s must be a whole number" % k)
        if not lo <= n <= hi:
            raise ActionError("%s must be between %d and %d" % (k, lo, hi))
        th[k] = n
    if th.get("eta_slip_crit", 99) < th.get("eta_slip_warn", 0) or th.get("hub_wait_crit", 99) < th.get("hub_wait_warn", 0) \
            or th.get("deviation_crit_nm", 99999) < th.get("deviation_warn_nm", 0) or th.get("pol_wait_crit", 99) < th.get("pol_wait_warn", 0) or th.get("pod_wait_crit", 99) < th.get("pod_wait_warn", 0) or th.get("empty_return_crit", 99) < th.get("empty_return_warn", 0):
        raise ActionError("A critical threshold cannot be lower than its warning threshold")
    email = {}
    for k in ("to", "cc", "critical_to", "escalate_to", "summary_to"):
        if k in (data.get("email") or {}):
            addrs = [a.strip() for a in data["email"][k] if a.strip()]
            bad = [a for a in addrs if not EMAIL.match(a)]
            if bad:
                raise ActionError("Not a valid email address: %s" % ", ".join(bad))
            email[k] = addrs
    mode = (data.get("email") or {}).get("mode")
    if mode and mode not in ("dry-run", "smtp"):
        raise ActionError("Email mode must be dry-run or smtp")
    sms = None
    if isinstance(data.get("sms"), dict):
        from . import notify
        d = data["sms"]
        try:
            sms = {"to": notify.clean_numbers(d.get("to") or [])}
        except ValueError as e:
            raise ActionError(str(e))
        if d.get("mode") in ("dry-run", "twilio"):
            sms["mode"] = d["mode"]
        if d.get("channel") in ("sms", "whatsapp"):
            sms["channel"] = d["channel"]
        if "from" in d:
            sms["from"] = re.sub(r"[\s()-]", "", d.get("from") or "")
            if sms["from"] and not notify.PHONE.match(sms["from"]):
                raise ActionError("The sending number must look like +14155238886")
    group_emails = None
    if isinstance(data.get("group_emails"), dict):
        group_emails = {}
        for g, addrs in data["group_emails"].items():
            addrs = [a.strip() for a in addrs if a.strip()]
            bad = [a for a in addrs if not EMAIL.match(a)]
            if bad:
                raise ActionError("Not a valid email address: %s" % ", ".join(bad))
            if g.strip() and addrs:
                group_emails[g.strip()] = addrs
    path = cfg.get("_path")
    if not path or os.path.basename(path) != "config.json":
        raise ActionError("No config.json to save to. Copy config.example.json to config.json first.")
    with open(path, encoding="utf-8") as f:
        disk = json.load(f)
    disk.setdefault("thresholds", {}).update(th)
    disk.setdefault("email", {}).update(email)
    if mode:
        disk["email"]["mode"] = mode
    if group_emails is not None:
        disk["group_emails"] = group_emails
    if sms is not None:
        disk.setdefault("sms", {}).update(sms)
    if "avoid_red_sea" in (data.get("map") or {}):
        disk.setdefault("map", {})["avoid_red_sea"] = bool(data["map"]["avoid_red_sea"])
    if isinstance(data.get("scac_map"), dict):
        clean = {}
        for k, v in data["scac_map"].items():
            if k.strip() and re.match(r"^[A-Za-z]{2,5}$", str(v).strip()):
                clean[k.strip().upper()] = str(v).strip().upper()
            elif k.strip():
                raise ActionError("'%s' is not a valid SCAC code" % v)
        disk["scac_map"] = clean
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(disk, f, indent=2)
    os.replace(tmp, path)
    cfg.setdefault("thresholds", {}).update(th)
    cfg.setdefault("email", {}).update({k: disk["email"][k] for k in disk["email"]})
    cfg["map"] = disk.get("map", {})
    cfg["sms"] = disk.get("sms", {})
    cfg["group_emails"] = disk.get("group_emails", {})
    cfg["scac_map"] = disk.get("scac_map", {})
    cfg["_scac"] = {re.sub(r"[^a-z0-9]", "", k.lower()): v for k, v in cfg["scac_map"].items()}
