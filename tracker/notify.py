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
