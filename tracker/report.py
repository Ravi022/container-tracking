"""The CEO report: one table, one row per open shipment, in the column order the CEO asked for, plus a few extra columns on the right.

Everything comes from the database (what the vendors reported). Missing values are shown as a dash, never invented.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

from .ingest import tidy_port
from .db import parse

# (key, heading, relative width for the PDF)
COLUMNS = [
    ("sl", "Sl No", 3.5), ("booking_no", "Booking Number", 10.5), ("liner", "Shipping Line", 8.2), ("pol", "POL", 8), ("pod", "POD", 8),
    ("containers", "No. of Containers", 7.8), ("types", "Type of Containers", 8), ("routing", "Routing", 12), ("vessel", "Vessel / Voyage", 10),
    ("eta_pol", "ETA @ POL", 7), ("etd_pol", "ETD @ POL", 7), ("eta_pod", "ETA @ POD", 7), ("transit", "Transit Time", 6),
    ("status", "Status", 9.5), ("delay", "Delay vs first ETA", 7), ("stage_days", "Days at current stage", 10), ("alert", "Alert", 14), ("updated", "Last updated", 7),
]
DASH = "-"


def _day(s: Optional[str]) -> str:
    d = parse(s)
    return d.strftime("%d %b %y") if d else DASH


def _types(counts: Counter) -> str:
    return ", ".join("%d x %s" % (n, t) for t, n in sorted(counts.items(), key=lambda x: (-x[1], x[0]))) or DASH


def build(conn, now: datetime) -> Dict:
    from .dwell import booking_stages
    alerts = {}
    for a in conn.execute("SELECT booking_id, severity, title FROM alerts WHERE status IN ('new','sent') AND ack_at IS NULL AND rule!='arrival'"
                          " ORDER BY CASE severity WHEN 'crit' THEN 0 ELSE 1 END, created_at"):
        alerts.setdefault(a["booking_id"], (a["severity"], a["title"]))
    rows: List[Dict] = []
    for b in conn.execute("SELECT * FROM bookings WHERE closed=0 ORDER BY CASE WHEN eta_pod IS NULL THEN 1 ELSE 0 END, eta_pod, booking_no"):
        types = Counter(r["ctype"] or "?" for r in conn.execute("SELECT ctype FROM containers WHERE booking_id=?", (b["id"],)))
        evs = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
        gate = sorted(e["ts"] for e in evs if e["type"] == "GATE_IN_POL" and not e["planned"] and e["ts"])
        etd, eta = parse(b["etd_pol"]), parse(b["eta_pod"])
        transit = round((eta - etd).total_seconds() / 86400) if etd and eta and eta > etd else None
        first = parse(b["eta_pod_original"]) or parse(next((h["eta_pod"] for h in conn.execute(
            "SELECT eta_pod FROM eta_history WHERE booking_id=? AND eta_pod IS NOT NULL ORDER BY seen_at", (b["id"],))), None))
        delay = round((eta - first).total_seconds() / 86400, 1) if eta and first else None
        stay = [s for s in booking_stages(evs, now) if s["ongoing"]]
        cur = max(stay, key=lambda s: s["start"]) if stay else None            # the stay the cargo is in now (latest start)
        where = {"pol": "loading port", "hub": "hub", "pod": "destination"}
        n = max(sum(types.values()), b["n_containers"] or 0)
        sev, title = alerts.get(b["id"], (None, None))
        rows.append({
            "id": b["id"], "booking_no": b["booking_no"], "liner": b["liner"] or DASH, "pol": b["pol"] or DASH, "pod": b["pod"] or DASH,
            "containers": n or DASH, "types": _types(types),
            "routing": " > ".join(tidy_port(x) for x in (b["pol"], b["hub"], b["pod"]) if x) or DASH,
            "vessel": " ".join(x for x in (b["vessel"], b["voyage"]) if x) or DASH,
            "eta_pol": _day(gate[0]) if gate else DASH,
            "etd_pol": _day(b["etd_pol"]), "eta_pod": _day(b["eta_pod"]),
            "transit": ("%d days" % transit) if transit else DASH,
            "status": b["status"] or "Not started",
            "delay": DASH if delay is None else ("on plan" if abs(delay) < 1 else "%+.0f days" % delay),
            "delay_days": delay,
            "stage_days": ("%.0f days at %s (%s)" % (cur["days"], tidy_port(cur["port"]), where.get(cur["stage"], ""))) if cur and cur["days"] >= 1 else DASH,
            "alert": title or DASH, "severity": sev,
            "updated": (parse(b["last_sync"]).strftime("%d %b, %H:%M") if parse(b["last_sync"]) else DASH),
        })
    for i, r in enumerate(rows, 1):
        r["sl"] = i
    late = sum(1 for r in rows if (r["delay_days"] or 0) >= 2)
    return {"generated": now.strftime("%d %b %Y, %H:%M"), "columns": [{"key": k, "label": l, "w": w} for k, l, w in COLUMNS], "rows": rows,
            "totals": {"shipments": len(rows), "containers": sum(r["containers"] for r in rows if isinstance(r["containers"], int)),
                       "late": late, "action": sum(1 for r in rows if r["severity"] == "crit")}}


def to_xlsx(rep: Dict, path: str) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "CEO report"
    ws.append(["Container report, %s" % rep["generated"]])
    ws["A1"].font = Font(bold=True, size=14)
    t = rep["totals"]
    ws.append(["%d shipments, %d containers, %d late, %d need action" % (t["shipments"], t["containers"], t["late"], t["action"])])
    ws.append([])
    ws.append([c["label"] for c in rep["columns"]])
    for c in ws[4]:
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0B6B5D")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    fills = {"crit": "FDE6E3", "warn": "FDEED3"}
    for r in rep["rows"]:
        ws.append([r[c["key"]] for c in rep["columns"]])
        fill = fills.get(r["severity"]) or ("FDEED3" if (r["delay_days"] or 0) >= 2 else None)
        if fill:
            for c in ws[ws.max_row]:
                c.fill = PatternFill("solid", fgColor=fill)
    for i, c in enumerate(rep["columns"], 1):
        ws.column_dimensions[ws.cell(4, i).column_letter].width = max(10, c["w"] * 2.4)
    ws.freeze_panes = "C5"
    wb.save(path)


def attachment(conn, now: datetime):
    """(filename, bytes, mime) of today's PDF, for the daily email."""
    return ("container-report-%s.pdf" % now.strftime("%Y%m%d"), to_pdf(build(conn, now)), "application/pdf")


def xlsx_bytes(rep: Dict) -> bytes:
    import io
    import os
    import tempfile
    fd, path = tempfile.mkstemp(suffix=".xlsx")
    os.close(fd)
    try:
        to_xlsx(rep, path)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def to_pdf(rep: Dict) -> bytes:
    from .pdf import table_pdf
    t = rep["totals"]
    return table_pdf("Container report", rep["generated"],
                     "%d shipments  |  %d containers  |  %d late  |  %d need action" % (t["shipments"], t["containers"], t["late"], t["action"]),
                     [(c["label"], c["w"]) for c in rep["columns"]],
                     [([str(r[c["key"]]) for c in rep["columns"]], r["severity"] or ("late" if (r["delay_days"] or 0) >= 2 else "")) for r in rep["rows"]],
                     "Data from the shipping lines via the tracking vendor, as of " + rep["generated"] + ". ETA @ POL is the actual gate-in date at the loading port. A dash means the line has not reported it.")
