"""Messages to people outside the dashboard: SMS or WhatsApp for critical alerts (Twilio), and status e-mails to buyers.

Config (config.json):
  "sms": {"mode": "dry-run" | "twilio", "channel": "sms" | "whatsapp", "from": "+1...", "to": ["+91..."]}
Secrets (.env): TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN. Nothing is sent while mode is "dry-run"; the text is saved in data/outbox instead.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Dict, List

from .db import iso

PHONE = re.compile(r"^\+\d{8,15}$")
API = "https://api.twilio.com/2010-04-01/Accounts/%s/Messages.json"


def _twilio(cfg_sms: Dict, to: str, body: str) -> None:
    sid, token = os.environ.get("TWILIO_ACCOUNT_SID", ""), os.environ.get("TWILIO_AUTH_TOKEN", "")
    if not sid or not token:
        raise RuntimeError("TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN are not set in .env")
    wa = cfg_sms.get("channel") == "whatsapp"
    pre = "whatsapp:" if wa else ""
    data = urllib.parse.urlencode({"From": pre + cfg_sms.get("from", ""), "To": pre + to, "Body": body}).encode()
    req = urllib.request.Request(API % sid, data=data, method="POST")
    req.add_header("Authorization", "Basic " + base64.b64encode(("%s:%s" % (sid, token)).encode()).decode())
    try:
        urllib.request.urlopen(req, timeout=20).read()
    except urllib.error.HTTPError as e:
        raise RuntimeError("Twilio refused the message (HTTP %s): %s" % (e.code, e.read()[:200].decode("utf-8", "replace")))


def send_text(cfg: Dict, body: str, root: str = ".") -> str:
    """Send `body` to every number in sms.to. Dry-run saves it to data/outbox instead."""
    sms = cfg.get("sms") or {}
    to = sms.get("to") or []
    if not to:
        return "no phone numbers set"
    if sms.get("mode", "dry-run") != "twilio":
        out = os.path.join(root, "data", "outbox")
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, "%s-sms.txt" % datetime.now().strftime("%Y%m%d-%H%M%S"))
        with open(path, "w", encoding="utf-8") as f:
            f.write("To: %s via %s\n\n%s\n" % (", ".join(to), sms.get("channel", "sms"), body))
        return "saved to " + path
    for n in to:
        _twilio(sms, n, body)
    return "sent to %d number%s" % (len(to), "" if len(to) == 1 else "s")


def critical_text(conn, cfg: Dict, root: str = ".") -> str:
    """One text covering the critical alerts nobody has been texted about yet."""
    if not (cfg.get("sms") or {}).get("to"):
        return "no phone numbers set"
    rows = conn.execute(
        "SELECT a.id, a.title, b.booking_no, b.pod FROM alerts a JOIN bookings b ON b.id=a.booking_id"
        " WHERE a.severity='crit' AND a.status IN ('new','sent') AND a.texted_at IS NULL AND a.rule!='arrival' ORDER BY a.created_at").fetchall()
    if not rows:
        return "nothing to text"
    lines = ["%s: %s" % (r["booking_no"], r["title"]) for r in rows[:5]]
    body = "CRITICAL container alert%s (%d)\n%s%s\nDetails in the dashboard." % (
        "" if len(rows) == 1 else "s", len(rows), "\n".join(lines), "\n+%d more" % (len(rows) - 5) if len(rows) > 5 else "")
    result = send_text(cfg, body[:1500], root)
    conn.execute("UPDATE alerts SET texted_at=? WHERE id IN (%s)" % ",".join("?" * len(rows)), [iso(datetime.now())] + [r["id"] for r in rows])
    conn.commit()
    return result


def clean_numbers(values: List[str]) -> List[str]:
    out = []
    for v in values:
        v = re.sub(r"[\s()-]", "", v or "")
        if not v:
            continue
        if not PHONE.match(v):
            raise ValueError("Not a phone number with country code (like +919876543210): %s" % v)
        out.append(v)
    return out


def buyer_updates(conn, cfg: Dict, root: str = ".", now: datetime = None) -> List[str]:
    """E-mail the people subscribed to a group when the status of one of its shipments changes.

    Opt-in: only groups listed in config.json "group_emails" ({"Group name": ["a@x.com", ...]}) are mailed. The first time a shipment is
    seen its current status is only recorded, nobody is mailed. Recipients get the booking, route, status, vessel and ETA, never alerts or notes."""
    from html import escape
    from .alerts import send_email
    now = now or datetime.now()
    subs = {str(k).strip().lower(): [a for a in v if a] for k, v in (cfg.get("group_emails") or {}).items() if v}
    sent: List[str] = []
    changes: Dict[str, List] = {}
    for b in conn.execute("SELECT * FROM bookings WHERE closed=0").fetchall():
        status = b["status"] or "Not started"
        if b["notified_status"] is None:
            conn.execute("UPDATE bookings SET notified_status=? WHERE id=?", (status, b["id"]))
            continue
        if b["notified_status"] == status:
            continue
        g = (b["group_name"] or "").strip().lower()
        if g in subs:
            changes.setdefault(g, []).append((b, b["notified_status"], status))
        conn.execute("UPDATE bookings SET notified_status=? WHERE id=?", (status, b["id"]))
    for g, items in changes.items():
        subject = "Shipment update: %s" % (items[0][0]["booking_no"] if len(items) == 1 else "%d shipments" % len(items))
        rows = "".join(
            "<tr><td style='padding:8px 10px;border-bottom:1px solid #e3e7ee'><b>%s</b><br><span style='color:#5a6678'>%s to %s</span></td>"
            "<td style='padding:8px 10px;border-bottom:1px solid #e3e7ee'>%s &rarr; <b>%s</b>%s</td></tr>" % (
                escape(b["booking_no"]), escape(b["pol"] or "?"), escape(b["pod"] or "?"), escape(old), escape(new),
                "<br><span style='color:#5a6678'>ETA %s</span>" % escape(str(b["eta_pod"])[:10]) if b["eta_pod"] else "") for b, old, new in items)
        html = ("<div style='font-family:Segoe UI,Arial,sans-serif;max-width:640px;color:#0f1a2b'><h2 style='margin:0 0 10px'>%s</h2>"
                "<table style='width:100%%;border-collapse:collapse'>%s</table><p style='color:#8a94a6;font-size:12px'>Automatic status update.</p></div>") % (escape(subject), rows)
        text = "\n".join("%s (%s to %s): %s -> %s%s" % (b["booking_no"], b["pol"] or "?", b["pod"] or "?", old, new,
                                                      ", ETA " + str(b["eta_pod"])[:10] if b["eta_pod"] else "") for b, old, new in items)
        try:
            sent.append("%s: %s" % (subject, send_email(cfg, subject, text, html, root=root, to_override=subs[g])))
        except Exception as e:                                  # one failed mail must not stop the others
            sent.append("%s: FAILED %s" % (subject, e))
    conn.commit()
    return sent
