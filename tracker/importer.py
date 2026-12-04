"""Reads the Container Tracking Report (Excel or CSV) into the database.

The column names match your current report. Extra optional columns unlock more features:
  B/L No, Container Nos, Buyer, Latest Delivery Date, Penalty Per Day, Free Days, POL
Rows like "ABIDJAN, IVORY COAST Total" and "Grand Total" are skipped automatically.
Importing the same file again updates existing bookings and never resets the original ETA/ETD.
"""
from __future__ import annotations

import csv
import re
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .db import iso

ALIASES = {
    "countrypod": "pod_raw", "country": "pod_raw", "pod": "pod_raw", "portofdischarge": "pod_raw",
    "bookingno": "booking_no", "booking": "booking_no", "bookingnumber": "booking_no",
    "noofcntr": "n_containers", "ofcntr": "n_containers", "noofcontainers": "n_containers", "containers": "n_containers",
    "liner": "liner", "shippingline": "liner", "carrier": "liner",
    "status": "status",
    "gateinfactory": "plant_gate_in", "gateinplant": "plant_gate_in",
    "dispatchfromplant": "plant_dispatch",
    "etdpol": "etd_pol", "etd": "etd_pol",
    "etapod": "eta_pod", "eta": "eta_pod",
    "transittimedays": "transit_days", "transittime": "transit_days",
    "1stremarks": "remark1", "2ndremarks": "remark2",
    "blno": "bl_no", "bl": "bl_no", "billoflading": "bl_no", "blnumber": "bl_no",
    "containernos": "container_nos", "containernumbers": "container_nos", "containerno": "container_nos",
    "buyer": "buyer", "customer": "buyer", "consignee": "buyer",
    "latestdeliverydate": "latest_delivery", "deliverydeadline": "latest_delivery", "lastdeliverydate": "latest_delivery",
    "penaltyperday": "penalty_per_day", "penaltyday": "penalty_per_day",
    "freedays": "free_days", "pol": "pol", "portofloading": "pol",
}
STATUS_MAP = {"midsea": "Mid Sea", "atpol": "At POL", "byrailmovement": "By Rail", "byrail": "By Rail",
              "atpod": "At POD", "delivered": "Delivered", "atplant": "At plant"}
DATE_FIELDS = ("plant_gate_in", "plant_dispatch", "etd_pol", "eta_pod", "latest_delivery")
DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%Y-%m-%d", "%d/%m/%y", "%d-%b-%Y", "%d %b %Y")


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def to_date(v: Any) -> Optional[datetime]:
    if isinstance(v, datetime):
        return v.replace(hour=0, minute=0, second=0, microsecond=0)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    s = str(v or "").strip()
    if not s:
        return None
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    return None


def split_pod(raw: str) -> Tuple[str, str]:
    """'ABIDJAN, IVORY COAST' -> ('Abidjan', 'Ivory Coast'); drops notes like '- Seamless'."""
    s = re.split(r"\s+-\s+", raw or "")[0].strip()
    if "," in s:
        port, country = s.rsplit(",", 1)
    else:
        port, country = s, ""
    return port.strip().title(), country.strip().title()


def read_rows(path: str) -> List[List[Any]]:
    if path.lower().endswith((".xlsx", ".xlsm")):
        try:
            import openpyxl
        except ImportError:
            raise SystemExit("Reading .xlsx needs openpyxl:  pip install openpyxl   (or save the sheet as CSV)")
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.active
        return [list(r) for r in ws.iter_rows(values_only=True)]
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [list(r) for r in csv.reader(f)]


def parse_report(rows: Iterable[List[Any]]) -> Tuple[List[Dict[str, Any]], List[str]]:
    rows = list(rows)
    header_idx, cols = None, {}
    for i, r in enumerate(rows[:30]):
        m = {j: ALIASES[_norm(c)] for j, c in enumerate(r) if _norm(c) in ALIASES}
        if "booking_no" in m.values() and len(m) >= 5:
            header_idx, cols = i, m
            break
    if header_idx is None:
        raise ValueError("Could not find the header row. It needs at least 'Booking No' and a few other report columns.")
    out, warnings, last_pod = [], [], ""
    for n, r in enumerate(rows[header_idx + 1:], start=header_idx + 2):
        rec = {cols[j]: r[j] for j in cols if j < len(r) and r[j] not in (None, "")}
        text = " ".join(str(c) for c in r if c).lower()
        bk = str(rec.get("booking_no", "")).strip()
        if not bk or "total" in text:
            continue
        if rec.get("pod_raw"):
            last_pod = str(rec["pod_raw"])
        port, country = split_pod(last_pod)
        b: Dict[str, Any] = {"booking_no": bk, "pod": port, "country": country}
        for k in ("bl_no", "liner", "buyer", "remark1", "remark2", "pol"):
            if rec.get(k) is not None:
                b[k] = str(rec[k]).strip()
        for k in DATE_FIELDS:
            if k in rec:
                d = to_date(rec[k])
                if d is None:
                    warnings.append("row %d: could not read date '%s' in %s" % (n, rec[k], k))
                b[k] = d
        for k, cast in (("n_containers", int), ("transit_days", int), ("free_days", int), ("penalty_per_day", float)):
            if k in rec:
                try:
                    b[k] = cast(float(str(rec[k]).replace(",", "")))
                except ValueError:
                    warnings.append("row %d: '%s' is not a number in %s" % (n, rec[k], k))
        if "status" in rec:
            b["status"] = STATUS_MAP.get(_norm(rec["status"]), str(rec["status"]).strip())
        if rec.get("container_nos"):
            b["container_nos"] = [c for c in re.split(r"[,\s;/]+", str(rec["container_nos"]).upper()) if c]
        out.append(b)
    return out, warnings


def import_file(conn, path: str, scac_map: Dict[str, str]) -> Dict[str, int]:
    bookings, warnings = parse_report(read_rows(path))
    now = iso(datetime.now())
    added = updated = 0
    for b in bookings:
        row = conn.execute("SELECT * FROM bookings WHERE booking_no=?", (b["booking_no"],)).fetchone()
        liner = b.get("liner") or (row["liner"] if row else "")
        scac = scac_map.get(_norm(liner)) if liner else None
        vals = {k: (iso(v) if isinstance(v, datetime) else v) for k, v in b.items() if k != "container_nos"}
        if scac:
            vals["scac"] = scac
        vals["updated_at"] = now
        if row is None:
            vals["eta_pod_original"] = vals.get("eta_pod")
            vals["etd_pol_original"] = vals.get("etd_pol")
            vals.setdefault("pol", "Kolkata")
            cols = ", ".join(vals)
            conn.execute("INSERT INTO bookings(%s) VALUES (%s)" % (cols, ",".join("?" * len(vals))), list(vals.values()))
            added += 1
        else:
            if row["eta_pod_original"] is None and vals.get("eta_pod"):
                vals["eta_pod_original"] = vals["eta_pod"]
            if row["etd_pol_original"] is None and vals.get("etd_pol"):
                vals["etd_pol_original"] = vals["etd_pol"]
            conn.execute("UPDATE bookings SET %s WHERE id=?" % ", ".join("%s=?" % k for k in vals),
                         list(vals.values()) + [row["id"]])
            updated += 1
        bid = conn.execute("SELECT id FROM bookings WHERE booking_no=?", (b["booking_no"],)).fetchone()["id"]
        for c in b.get("container_nos", []):
            conn.execute("INSERT OR IGNORE INTO containers(booking_id, container_no) VALUES (?,?)", (bid, c))
        _plant_events(conn, bid, b)
    conn.commit()
    for w in warnings:
        print("warning:", w)
    return {"added": added, "updated": updated, "warnings": len(warnings)}


def _plant_events(conn, bid: int, b: Dict[str, Any]) -> None:
    """Factory-side dates from the report become events, so they appear on the same timeline."""
    for key, etype in (("plant_gate_in", "PLANT_GATE_IN"), ("plant_dispatch", "PLANT_DISPATCH")):
        d = b.get(key)
        if d:
            conn.execute("INSERT OR IGNORE INTO events(booking_id, container_no, source, type, location, ts, planned)"
                         " VALUES (?,?,?,?,?,?,0)", (bid, "", "report", etype, "Plant", iso(d)))
