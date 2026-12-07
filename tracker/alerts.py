"""Stores findings, emails only what is new, and builds the daily CEO summary."""
from __future__ import annotations

import os
import re
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from html import escape
from typing import Dict, List

from .db import iso
from .rules import evaluate

SEV = {"crit": 2, "warn": 1, "info": 0}
COLOR = {"crit": "#cc2d43", "warn": "#bd7300", "info": "#1f4fd8"}


def settings(cfg) -> Dict:
    """Thresholds plus the two config values the vessel rules need (watch zones, avoid-Red-Sea), for evaluate()."""
    cfg = cfg or {}
    th = dict(cfg.get("thresholds") or {})
    th["_zones"] = cfg.get("watch_zones")
    th["_avoid_red_sea"] = bool((cfg.get("map") or {}).get("avoid_red_sea"))
    return th


def refresh_alerts(conn, now: datetime, thresholds: Dict) -> Dict[str, int]:
    """Run every rule. New problems become 'new' alerts; problems that went away are 'resolved'."""
    created = resolved = 0
    from . import congestion
    thresholds = dict(thresholds, _congestion=congestion.compute(conn, now, thresholds))
    for b in conn.execute("SELECT * FROM bookings").fetchall():
        events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=?", (b["id"],))]
        boxes = [dict(r) for r in conn.execute("SELECT * FROM containers WHERE booking_id=?", (b["id"],))]
        vessel = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                              (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
        positions = [dict(r) for r in conn.execute("SELECT ts, lat, lon, navstat, speed_knots FROM vessel_positions WHERE imo=? ORDER BY ts", (vessel["imo"],))] if vessel else []
        pod_port = conn.execute("SELECT name, lat, lon FROM ports WHERE locode=? AND lat IS NOT NULL", (b["pod_locode"],)).fetchone() if b["pod_locode"] else None
        found = evaluate(dict(b), events, now, thresholds, boxes, dict(vessel) if vessel else None, positions, dict(pod_port) if pod_port else None)
        keys = {(f.rule, f.key) for f in found}
        for f in found:
            cur = conn.execute(
                "INSERT OR IGNORE INTO alerts(booking_id, rule, key, severity, title, detail, action, exposure, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (b["id"], f.rule, f.key, f.severity, f.title, f.detail, f.action, f.exposure, iso(now)))
            created += cur.rowcount
            if not cur.rowcount:      # still open: keep the wording current ("9 days so far" must not stay 9 forever)
                conn.execute("UPDATE alerts SET title=?, detail=?, action=?, exposure=? WHERE booking_id=? AND rule=? AND key=? AND status IN ('new','sent')",
                             (f.title, f.detail, f.action, f.exposure, b["id"], f.rule, f.key))
        for a in conn.execute("SELECT id, rule, key FROM alerts WHERE booking_id=? AND status IN ('new','sent')", (b["id"],)).fetchall():
            if (a["rule"], a["key"]) not in keys:
                conn.execute("UPDATE alerts SET status='resolved', resolved_at=? WHERE id=?", (iso(now), a["id"]))
                resolved += 1
    conn.commit()
    return {"new": created, "resolved": resolved}


def _route(b) -> str:
    return "%s to %s" % (b["pol"] or "?", b["pod"] or "?")


def _rows(conn, status_sql: str):
    return conn.execute(
        "SELECT a.*, b.booking_no, b.pol, b.pod, b.country, b.liner, b.n_containers, b.eta_pod FROM alerts a"
        " JOIN bookings b ON b.id=a.booking_id WHERE " + status_sql +
        " ORDER BY CASE a.severity WHEN 'crit' THEN 0 WHEN 'warn' THEN 1 ELSE 2 END, a.created_at DESC").fetchall()


def _html_alerts(rows, heading: str, intro: str) -> str:
    items = []
    for a in rows:
        c = COLOR.get(a["severity"], "#555")
        exp = ""
        items.append(
            "<tr><td style='padding:12px 14px;border-bottom:1px solid #e3e7ee;border-left:4px solid %s'>"
            "<div style='font-size:12px;color:#5a6678'>%s &middot; %s &middot; %s &middot; %s containers</div>"
            "<div style='font-weight:600;font-size:15px;margin:3px 0'>%s</div>"
            "<div style='color:#333'>%s</div>%s"
            "<div style='margin-top:4px;color:#1f4fd8'>Next step: %s</div></td></tr>" % (
                c, escape(a["booking_no"]), escape(_route(a)), escape(a["liner"] or ""), (a["n_containers"] if a["n_containers"] is not None else 1),
                escape(a["title"]), escape(a["detail"] or ""), exp, escape(a["action"] or "")))
    return ("<div style='font-family:Segoe UI,Arial,sans-serif;max-width:720px;color:#0f1a2b'>"
            "<h2 style='margin:0 0 4px'>%s</h2><p style='color:#5a6678;margin:0 0 14px'>%s</p>"
            "<table style='width:100%%;border-collapse:collapse'>%s</table>"
            "<p style='color:#8a94a6;font-size:12px;margin-top:16px'>Sent by the container tracking system.</p></div>"
            % (escape(heading), escape(intro), "".join(items)))


def _text_alerts(rows) -> str:
    return "\n\n".join("[%s] %s | %s\n%s\n%s\nNext step: %s" % (
        a["severity"].upper(), a["booking_no"], _route(a), a["title"], a["detail"] or "", a["action"] or "") for a in rows)


def compose_alert_email(conn):
    rows = _rows(conn, "a.status='new'")
    if not rows:
        return None
    crit = sum(1 for r in rows if r["severity"] == "crit")
    subject = "%s%d new container alert%s" % ("[CRITICAL] " if crit else "", len(rows), "" if len(rows) == 1 else "s")
    if all(r["rule"] == "arrival" for r in rows):
        subject = "%d shipment%s %s" % (len(rows), "" if len(rows) == 1 else "s",
                                       "arrived" if all(r["key"] == "arrived" for r in rows) else "arriving soon or arrived")
        subject = "Arrival notice: " + subject
    if crit:
        subject += " (%d critical)" % crit
    html = _html_alerts(rows, subject, "New since the last check. Each item appears once.")
    return subject, _text_alerts(rows), html, [r["id"] for r in rows]


def compose_digest(conn, now: datetime):
    b = conn.execute("SELECT status, COUNT(*) n, SUM(n_containers) c FROM bookings WHERE closed=0 GROUP BY status").fetchall()
    total = sum(r["n"] for r in b)
    open_alerts = _rows(conn, "a.status IN ('new','sent')")
    crit = [r for r in open_alerts if r["severity"] == "crit"]
    stat = "".join("<td style='padding:10px 14px;border:1px solid #e3e7ee;text-align:center'><div style='font-size:22px;font-weight:700'>%s</div>"
                   "<div style='font-size:12px;color:#5a6678'>%s</div></td>" % (r["n"], escape(r["status"] or "Not started")) for r in b)
    subject = "Daily container summary: %d open bookings, %d critical" % (total, len(crit))
    top = open_alerts[:12]
    body = (_html_alerts(top, subject, "%s. Showing the %d most serious open issues." % (now.strftime("%A %d %B %Y"), len(top)))
            .replace("<table style='width:100%%", "<table style='width:100%%"))
    summary = "<table style='margin:0 0 18px;border-collapse:collapse'><tr>%s</tr></table>" % stat
    html = body.replace("<table style='width:100%;border-collapse:collapse'>", summary + "<table style='width:100%;border-collapse:collapse'>", 1)
    text = "%s\n\n%s" % (subject, _text_alerts(top))
    return subject, text, html


def send_email(cfg: Dict, subject: str, text: str, html: str, critical: bool = False, root: str = ".", to_override=None, attachments=None) -> str:
    """mode 'dry-run' writes the email to data/outbox; mode 'smtp' really sends it."""
    em = cfg.get("email", {})
    login = os.environ.get(em.get("username_env", "SMTP_USER"), "")
    if not em.get("from") or "your-company" in em.get("from", ""):
        em = dict(em, **{"from": login if "@" in login else "tracking@example.com"})
    to = list(to_override) if to_override else (em.get("critical_to") if critical and em.get("critical_to") else em.get("to")) or []
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, em.get("from", "tracking@example.com"), ", ".join(to)
    if em.get("cc") and not to_override:
        msg["Cc"] = ", ".join(em["cc"])
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    for name, data, mime in (attachments or []):
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    if em.get("mode", "dry-run") != "smtp":
        out = os.path.join(root, "data", "outbox")
        os.makedirs(out, exist_ok=True)
        name = "%s-%s.html" % (datetime.now().strftime("%Y%m%d-%H%M%S"), re.sub(r"[^a-z0-9]+", "-", subject.lower())[:50])
        path = os.path.join(out, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write("<!-- To: %s | Subject: %s -->\n%s" % (", ".join(to), subject, html))
        for aname, adata, _m in (attachments or []):
            with open(os.path.join(out, name.rsplit(".", 1)[0] + "-" + aname), "wb") as f:
                f.write(adata)
        return "saved to " + path
    user = os.environ.get(em.get("username_env", "SMTP_USER"), "")
    pw = os.environ.get(em.get("password_env", "SMTP_PASSWORD"), "")
    with smtplib.SMTP(em["smtp_host"], int(em.get("smtp_port", 587)), timeout=30) as s:
        if em.get("use_starttls", True):
            s.starttls(context=ssl.create_default_context())
        if user:
            s.login(user, pw)
        s.send_message(msg, to_addrs=to + ([] if to_override else list(em.get("cc", []))))
    return "sent to " + ", ".join(to)


def escalate(conn, cfg: Dict, now: datetime, root: str = ".") -> str:
    """Critical alerts nobody acknowledged within `escalate_hours` go once to email.escalate_to (a second person)."""
    to = (cfg.get("email") or {}).get("escalate_to") or []
    if not to:
        return "no escalation address set"
    hours = float((cfg.get("thresholds") or {}).get("escalate_hours", 24))
    cutoff = iso(now - timedelta(hours=hours))
    rows = conn.execute(
        "SELECT a.*, b.booking_no, b.pol, b.pod, b.country, b.liner, b.n_containers, b.eta_pod FROM alerts a JOIN bookings b ON b.id=a.booking_id"
        " WHERE a.severity='crit' AND a.status IN ('new','sent') AND a.ack_at IS NULL AND a.escalated_at IS NULL AND a.created_at <= ?"
        " ORDER BY a.created_at", (cutoff,)).fetchall()
    if not rows:
        return "nothing to escalate"
    subject = "ESCALATION: %d critical alert%s not acknowledged for %d hours" % (len(rows), "" if len(rows) == 1 else "s", int(hours))
    html = _html_alerts(rows, subject, "Nobody has acknowledged these in the dashboard. Please check with the team.")
    result = send_email(cfg, subject, _text_alerts(rows), html, root=root, to_override=to)
    conn.execute("UPDATE alerts SET escalated_at=? WHERE id IN (%s)" % ",".join("?" * len(rows)), [iso(now)] + [r["id"] for r in rows])
    conn.commit()
    return "%s: %s" % (subject, result)


def send_new_alerts(conn, cfg: Dict, root: str = ".") -> str:
    mail = compose_alert_email(conn)
    if not mail:
        return "nothing new to send"
    subject, text, html, ids = mail
    result = send_email(cfg, subject, text, html, critical="[CRITICAL]" in subject, root=root)
    conn.execute("UPDATE alerts SET status='sent', sent_at=? WHERE id IN (%s)" % ",".join("?" * len(ids)), [iso(datetime.now())] + ids)
    conn.commit()
    return "%s: %s" % (subject, result)
