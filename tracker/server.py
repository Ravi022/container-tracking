"""The dashboard's web server: a JSON API plus the static pages. Standard library only.

Safety rules built in:
  * if DASHBOARD_PASSWORD is set, every /api call needs a login; the server refuses to listen on a
    non-local address without one;
  * every change (POST) must carry the X-Requested-With header, so another website cannot trigger it;
  * the vendor webhook is the one open door, and it only accepts a correctly signed request.
"""
from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import mimetypes
import os
import secrets
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import actions, alerts, analytics, ingest, sharing
from .actions import ActionError
from .db import connect, iso, parse, tidy_port
from .geo import build_map
from .rules import DEFAULTS

SIGNATURE_HEADER = "X-T49-Webhook-Signature"
_sync_lock = threading.Lock()
_last_sync_at = [0.0]
JOB = {"running": False, "started": None, "finished": None, "stats": None, "error": None, "scope": None}
SESSIONS = {}            # token -> expiry time
LOGIN_FAILS = {}         # ip -> [timestamps]


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    """The vendor signs the raw body with the webhook secret (HMAC-SHA256, hex). Reject anything else."""
    if not secret or not signature:
        return False
    want = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, signature.strip().lower())


def _run_sync(db_path: str, cfg: dict, only: int = None) -> None:
    try:
        from .providers import get_provider
        c = connect(db_path)
        try:
            stats = ingest.sync(c, get_provider((cfg or {}).get("provider", "terminal49"), cfg or {}), only=only)
            try:                                       # ships named by this sync get their IMO/MMSI straight away
                from . import vesselids
                found = vesselids.lookup_new_ships(c, cfg or {}, db_path)
                if found and found.get("saved"):
                    stats = dict(stats, ships_found=found["saved"])
            except Exception as e:
                stats = dict(stats, ship_lookup_error=str(e)[:200])
            alerts.refresh_alerts(c, datetime.now(), alerts.settings(cfg))
            JOB.update(stats=stats, error=None)
        finally:
            c.close()
    except Exception as e:        # a failure must never kill the server; show it on screen instead
        JOB.update(stats=None, error=str(e)[:300])
    finally:
        JOB.update(running=False, finished=iso(datetime.now()))
        _sync_lock.release()


def start_sync(db_path: str, cfg: dict, only: int = None, min_gap: float = 0.0) -> bool:
    """Run a vendor sync in the background. Returns False if one is already running (or too recent)."""
    if time.time() - _last_sync_at[0] < min_gap or not _sync_lock.acquire(blocking=False):
        return False
    _last_sync_at[0] = time.time()
    JOB.update(running=True, started=iso(datetime.now()), finished=None, stats=None, error=None, scope="one booking" if only else "all open bookings")
    threading.Thread(target=_run_sync, args=(db_path, cfg, only), daemon=True).start()
    return True


def resync_in_background(db_path: str, cfg: dict, min_gap: float = 30.0) -> bool:
    """A webhook means 'something changed'. Pull the fresh data, at most once per `min_gap` seconds."""
    return start_sync(db_path, cfg, None, min_gap)


def _rows(cur):
    return [dict(r) for r in cur.fetchall()]


def _json_list(v):
    try:
        return json.loads(v) if isinstance(v, str) else (v or [])
    except ValueError:
        return []


def _csv(rows, columns):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(columns)
    for r in rows:
        w.writerow([("" if r.get(c) is None else r.get(c)) for c in columns])
    return out.getvalue().encode("utf-8-sig")        # BOM so Excel opens it with the right encoding


BAD_LINKS: dict = {}            # client address -> times of recent failed share-link lookups


def make_handler(db_path: str, static_dir: str, cfg: dict = None):
    cfg = cfg if cfg is not None else {}
    root = os.path.dirname(os.path.dirname(os.path.abspath(db_path)))

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        # ---------- plumbing ----------
        def _send(self, body: bytes, code=200, ctype="application/json", extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200, extra=None):
            self._send(json.dumps(obj, default=str).encode(), code, extra=extra)

        def _fail(self, msg, code=400):
            self._json({"error": msg}, code)

        def _password(self):
            return os.environ.get("DASHBOARD_PASSWORD", "")

        def _authed(self) -> bool:
            if not self._password():
                return True
            cookie = self.headers.get("Cookie", "")
            tok = next((p.split("=", 1)[1] for p in (x.strip() for x in cookie.split(";")) if p.startswith("session=")), "")
            exp = SESSIONS.get(tok)
            if exp and exp > time.time():
                return True
            SESSIONS.pop(tok, None)
            return False

        def _body(self, limit=14_000_000) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ActionError("Request is too large")
            return self.rfile.read(n)

        # ---------- POST ----------
        def do_POST(self):
            u = urlparse(self.path)
            if u.path == "/webhooks/terminal49":
                return self._webhook()
            if self.headers.get("X-Requested-With") != "tracker":
                return self._fail("Missing X-Requested-With header", 403)
            if u.path == "/api/login":
                return self._login()
            if not self._authed():
                return self._fail("Login required", 401)
            try:
                data = json.loads(self._body() or b"{}")
            except ValueError:
                return self._fail("Body must be JSON")
            except ActionError as e:
                return self._fail(str(e), 413)
            conn = connect(db_path)
            try:
                return self._post(u.path, data, conn)
            except ActionError as e:
                return self._fail(str(e))
            finally:
                conn.close()

        def _login(self):
            ip = self.client_address[0]
            recent = [t for t in LOGIN_FAILS.get(ip, []) if t > time.time() - 300]
            if len(recent) >= 5:
                return self._fail("Too many attempts. Wait a few minutes.", 429)
            try:
                pw = json.loads(self._body() or b"{}").get("password", "")
            except (ValueError, ActionError):
                pw = ""
            real = self._password()
            if not real:
                return self._json({"ok": True})
            if not hmac.compare_digest(str(pw).encode(), real.encode()):
                LOGIN_FAILS[ip] = recent + [time.time()]
                time.sleep(1)
                return self._fail("Wrong password", 401)
            tok = secrets.token_urlsafe(32)
            SESSIONS[tok] = time.time() + 86400
            return self._json({"ok": True}, extra={"Set-Cookie": "session=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=86400" % tok})

        def _webhook(self):
            body = self._body(2_000_000)
            secret = os.environ.get("TERMINAL49_WEBHOOK_SECRET", "")
            ok = verify_signature(secret, body, self.headers.get(SIGNATURE_HEADER, ""))
            event = ""
            try:
                event = ((json.loads(body or b"{}").get("data") or {}).get("attributes") or {}).get("event", "")
            except ValueError:
                pass
            conn = connect(db_path)
            try:
                conn.execute("INSERT INTO webhook_log(received_at, event, valid, note) VALUES (?,?,?,?)",
                             (datetime.now().isoformat(timespec="seconds"), event, int(ok),
                              "" if ok else ("no secret configured" if not secret else "bad signature")))
                conn.commit()
            finally:
                conn.close()
            if not ok:
                return self._json({"error": "invalid signature"}, 401)
            return self._json({"ok": True, "sync_started": resync_in_background(db_path, cfg)})

        def _post(self, path, d, conn):
            parts = path.strip("/").split("/")          # api, bookings, 3, update
            if path == "/api/shares":
                bid = d.get("booking_id")
                days = d.get("days")
                r = sharing.create(conn, d.get("kind"), int(bid) if bid else None, d.get("group_by"), d.get("group_value"), d.get("label", ""),
                                   None if days in (None, "", 0, "0", "never") else days, bool(d.get("show_map", True)))
                return self._json({"ok": True, "share": r, "public_url": (cfg.get("public_url") or "").rstrip("/")})
            if len(parts) == 4 and parts[1] == "shares" and parts[3] == "revoke":
                sharing.revoke(conn, int(parts[2]))
                return self._json({"ok": True})
            if path == "/api/logout":
                return self._json({"ok": True}, extra={"Set-Cookie": "session=; Max-Age=0; Path=/"})
            if path == "/api/bookings":
                bid = actions.add_booking(conn, cfg, d)
                return self._json({"ok": True, "id": bid})
            if path == "/api/sync":
                only = int(d["booking_id"]) if d.get("booking_id") else None
                return self._json({"started": start_sync(db_path, cfg, only), "job": JOB})
            if path == "/api/vessels/bulk":
                from . import datadocked
                key = os.environ.get("DATADOCKED_API_KEY", "")
                look = datadocked.Client(key, timeout=40).ids if key else None
                r = actions.add_vessel_bulk(conn, cfg, d.get("text", ""), look)
                if r["added"]:
                    from . import vesselpos
                    try:
                        vesselpos.vessel_only_sync(conn)
                    except Exception:
                        pass
                return self._json(r)
            if path == "/api/vessels/track":
                return self._json(actions.add_vessel_shipment(conn, cfg, d))
            if path == "/api/destinations/alias":
                return self._json(_teach_destination(conn, d))
            if path == "/api/vessels/refresh":
                return self._json(_refresh_vessels(conn, cfg, db_path))
            if path == "/api/vessels/poll":
                return self._json(_poll_one(conn, cfg, db_path, str(d.get("imo", ""))))
            if path == "/api/vessels/auto":
                from . import vesselids, vesselapi
                key = os.environ.get("VESSELAPI_API_KEY", "")
                if not key:
                    raise actions.ActionError("VESSELAPI_API_KEY is not set in .env")
                return self._json(vesselids.auto_resolve(conn, cfg, db_path, vesselapi.Client(key), force=True))
            if path == "/api/vessels/ids":
                from . import vesselids
                return self._json(vesselids.save(conn, cfg, d.get("name", ""), d.get("imo", ""), d.get("mmsi", ""), verify=not d.get("skip_check")))
            if path == "/api/report/send":
                from . import insights, report
                em = cfg.get("email") or {}
                to = em.get("summary_to") or em.get("to") or []
                if not to:
                    raise actions.ActionError("No email address is set. Add the summary address in Settings.")
                now = datetime.now()
                subj, text, html = insights.summary_email(conn, now)
                return self._json({"result": alerts.send_email(cfg, "Container report " + now.strftime("%d %b %Y"), text, html, root=root, to_override=to,
                                                               attachments=[report.attachment(conn, now)])})
            if path == "/api/ceo-summary/send":
                from . import insights
                subj, text, html = insights.summary_email(conn, datetime.now())
                to = (cfg.get("email") or {}).get("summary_to") or None
                return self._json({"ok": True, "result": alerts.send_email(cfg, subj, text, html, root=root, to_override=to)})
            if path == "/api/sms/test":
                from . import notify
                return self._json({"ok": True, "result": notify.send_text(cfg, "Test message from the container tracking system. No action needed.", root)})
            if path == "/api/alerts/run":
                found = alerts.refresh_alerts(conn, datetime.now(), alerts.settings(cfg))
                msg = alerts.send_new_alerts(conn, cfg, root) if d.get("send") else "not emailed"
                return self._json({"ok": True, **found, "email": msg})
            if path == "/api/testmail":
                subj, text, html = alerts.compose_digest(conn, datetime.now())
                note = "This is a test of the container tracking email. No action needed."
                return self._json({"ok": True, "result": alerts.send_email(cfg, "[TEST] " + subj, note + "\n\n" + text, html, root=root)})
            if path == "/api/import":
                try:
                    raw = base64.b64decode(d.get("content_b64") or "", validate=True)
                except ValueError:
                    raise ActionError("File could not be read")
                return self._json({"ok": True, "result": actions.import_upload(conn, cfg, d.get("filename", ""), raw)})
            if path == "/api/settings":
                actions.save_settings(cfg, d)
                return self._json({"ok": True})
            if len(parts) == 4 and parts[1] == "bookings" and parts[2].isdigit():
                bid, act = int(parts[2]), parts[3]
                if act == "update":
                    actions.update_booking(conn, bid, d)
                elif act == "delete":
                    actions.delete_booking(conn, bid)
                elif act == "notes":
                    actions.add_note(conn, bid, d.get("text", ""), d.get("author", ""))
                elif act == "track":
                    return self._track(conn, bid, d.get("action"))
                else:
                    return self._fail("Unknown action", 404)
                return self._json({"ok": True})
            if len(parts) == 4 and parts[1] == "alerts" and parts[2].isdigit():
                if parts[3] == "ack":
                    actions.ack_alert(conn, int(parts[2]), d.get("by", ""), d.get("note", ""))
                elif parts[3] == "unack":
                    actions.unack_alert(conn, int(parts[2]))
                else:
                    return self._fail("Unknown action", 404)
                return self._json({"ok": True})
            return self._fail("Not found", 404)

        def _track(self, conn, bid, action):
            b = conn.execute("SELECT provider_ref, booking_no FROM bookings WHERE id=?", (bid,)).fetchone()
            if action not in ("stop", "resume"):
                raise ActionError("action must be stop or resume")
            if not b:
                raise ActionError("Shipment not found")
            if b["provider_ref"]:         # tell the vendor too, so it stops counting against the plan
                from .providers import get_provider
                try:
                    prov = get_provider(cfg.get("provider", "terminal49"), cfg)
                    if hasattr(prov, "remove_from_portal"):
                        if action == "stop":
                            prov.remove_from_portal(b["booking_no"])
                            conn.execute("UPDATE bookings SET provider_ref=NULL WHERE id=?", (bid,))   # it is gone from the portal; a resume registers it afresh
                    else:
                        (prov.stop_tracking if action == "stop" else prov.resume_tracking)(b["provider_ref"])
                except Exception as e:
                    raise ActionError("The vendor refused: %s" % str(e)[:160])
            actions.set_closed(conn, bid, action == "stop")
            return self._json({"ok": True})

        # ---------- GET ----------
        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path.startswith("/api/share/"):
                return self._public_share(u.path[len("/api/share/"):])
            if u.path.startswith("/s/"):                    # the buyer's page: a plain static shell, the data comes from /api/share/<code>
                return self._static("/share.html", {"X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "origin"})
            if u.path.startswith("/api/"):
                if u.path == "/api/me":
                    return self._json({"auth_required": bool(self._password()), "authenticated": self._authed()})
                if not self._authed():
                    return self._fail("Login required", 401)
                conn = connect(db_path)
                try:
                    return self._get(u.path, q, conn)
                finally:
                    conn.close()
            self._static(u.path)

        def _get(self, path, q, conn):
            if path == "/api/bookings":
                return self._json(_rows(conn.execute(
                    "SELECT b.*, (SELECT COUNT(*) FROM alerts a WHERE a.booking_id=b.id AND a.status IN ('new','sent') AND a.ack_at IS NULL) open_alerts,"
                    " (SELECT MAX(CASE a.severity WHEN 'crit' THEN 2 ELSE 1 END) FROM alerts a WHERE a.booking_id=b.id AND a.status IN ('new','sent')) worst,"
                    " (SELECT COUNT(*) FROM containers c WHERE c.booking_id=b.id) known_containers,"
                    " (CASE WHEN b.closed=0 AND b.vessel IS NOT NULL AND b.vessel<>'' AND COALESCE(b.status,'') NOT IN ('At POD','Delivered')"
                    " AND NOT EXISTS (SELECT 1 FROM vessels v WHERE v.imo=b.vessel_imo AND v.mmsi IS NOT NULL AND v.mmsi<>'') THEN 1 ELSE 0 END) ship_missing"
                    " FROM bookings b ORDER BY b.closed, b.eta_pod")))
            if path.startswith("/api/bookings/"):
                return self._booking(conn, int(path.rsplit("/", 1)[1]))
            if path == "/api/alerts":
                status = q.get("status", ["open"])[0]
                where = {"open": "a.status IN ('new','sent')", "resolved": "a.status='resolved'"}.get(status, "1=1")
                return self._json(_rows(conn.execute(
                    "SELECT a.*, b.booking_no, b.pol, b.pod, b.liner FROM alerts a JOIN bookings b ON b.id=a.booking_id WHERE " + where +
                    " ORDER BY CASE a.severity WHEN 'crit' THEN 0 ELSE 1 END, a.created_at DESC")))
            if path == "/api/summary":
                return self._json({
                    "by_status": _rows(conn.execute("SELECT status, COUNT(*) bookings, SUM(n_containers) containers FROM bookings WHERE closed=0 GROUP BY status")),
                    "open_alerts": conn.execute("SELECT COUNT(*) FROM alerts WHERE status IN ('new','sent')").fetchone()[0],
                    "critical": conn.execute("SELECT COUNT(*) FROM alerts WHERE status IN ('new','sent') AND severity='crit'").fetchone()[0],
                    "last_sync": conn.execute("SELECT MAX(last_sync) FROM bookings").fetchone()[0]})
            if path == "/api/map":
                return self._json(build_map(conn, datetime.now(), cfg))
            if path == "/api/eta-compare":
                from . import compare
                return self._json(compare.compute(conn))
            if path == "/api/vessels":
                return self._json(_vessel_list(conn, cfg, db_path))
            if path == "/api/vessels/missing":
                from . import vesselids
                notes = vesselids.load_lookup(db_path)
                ships = vesselids.missing(conn)
                for sh in ships:
                    n = notes.get(sh["name"].upper())
                    sh["lookup"] = {"status": n["status"], "note": n["note"], "at": n["at"]} if n else None
                return self._json({"ships": ships, "auto": bool(os.environ.get("VESSELAPI_API_KEY"))})
            if path.startswith("/api/vessels/"):
                imo = path.rsplit("/", 1)[1]
                v = conn.execute("SELECT * FROM vessels WHERE imo=?", (imo,)).fetchone()
                if not v:
                    return self._fail("not found", 404)
                return self._json({"vessel": _vessel_row(dict(v)),
                                   "positions": _rows(conn.execute("SELECT * FROM vessel_positions WHERE imo=? ORDER BY ts DESC LIMIT 500", (imo,))),
                                   "bookings": _rows(conn.execute("SELECT id, booking_no, status, pol, pod, eta_pod FROM bookings WHERE vessel_imo=? OR vessel=?", (imo, v["name"])))})
            if path == "/api/containers":
                rows = _rows(conn.execute(
                    "SELECT c.*, b.booking_no, b.pol, b.pod, b.liner, b.eta_pod, b.vessel, b.voyage, b.status booking_status, b.closed FROM containers c"
                    " JOIN bookings b ON b.id=c.booking_id ORDER BY b.closed, b.eta_pod, c.container_no"))
                for r in rows:
                    r["holds"], r["fees"] = _json_list(r["holds"]), _json_list(r["fees"])
                    r.pop("info", None)
                return self._json(rows)
            if path == "/api/groups":
                by = (q.get("by") or ["group_name"])[0]
                try:
                    return self._json({"by": by, "options": sharing.GROUP_BY, "groups": sharing.groups(conn, by)})
                except actions.ActionError as e:
                    return self._fail(str(e))
            if path == "/api/shares":
                bid = (q.get("booking_id") or [None])[0]
                return self._json({"public_url": (cfg.get("public_url") or "").rstrip("/"),
                                   "shares": sharing.list_all(conn, booking_id=int(bid) if bid else None)})
            if path == "/api/dwell":
                from . import dwell
                return self._json(dwell.compute(conn, datetime.now(), cfg.get("thresholds")))
            if path == "/api/analytics":
                return self._json(analytics.compute(conn, datetime.now()))
            if path in ("/api/report", "/api/report.pdf", "/api/report.xlsx"):
                from . import report
                rep = report.build(conn, datetime.now())
                if path == "/api/report":
                    return self._json(rep)
                stamp = datetime.now().strftime("%Y%m%d")
                if path == "/api/report.pdf":
                    return self._send(report.to_pdf(rep), 200, "application/pdf", {"Content-Disposition": 'inline; filename="container-report-%s.pdf"' % stamp})
                return self._send(report.xlsx_bytes(rep), 200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                  {"Content-Disposition": 'attachment; filename="container-report-%s.xlsx"' % stamp})
            if path == "/api/ceo-summary":
                from . import insights
                from .schedule import DEFAULTS as _SD
                hrs = float(dict(_SD, **(cfg.get("schedule") or {}))["summary_hours"])
                return self._json(insights.summary_cached(conn, datetime.now(), db_path, cfg.get("thresholds"), hrs))
            if path == "/api/delays":
                from . import insights
                return self._json({"delays": insights.delays(conn, datetime.now()), "reliability": insights.reliability(conn, datetime.now())})
            if path == "/api/calendar":
                from . import insights
                return self._json(insights.calendar(conn, (q.get("month") or [""])[0], datetime.now()))
            if path == "/api/tracking":
                return self._json(_rows(conn.execute(
                    "SELECT b.id, b.booking_no, b.liner, b.pol, b.pod, b.scac, b.provider_ref, b.closed, b.last_sync, b.line_checked_at, b.tracking_stopped,"
                    " t.status, t.failed_reason, t.is_retrying, t.retry_count, t.created_at registered_at FROM bookings b"
                    " LEFT JOIN tracking_requests t ON t.booking_id=b.id ORDER BY b.booking_no")))
            if path == "/api/lines":
                rows = _rows(conn.execute(
                    "SELECT b.liner, b.scac, COUNT(*) bookings, SUM(b.provider_ref IS NOT NULL) tracked FROM bookings b GROUP BY b.liner, b.scac"))
                info = {r["scac"]: json.loads(r["provided_data"] or "{}") for r in conn.execute("SELECT * FROM shipping_lines")}
                for r in rows:
                    r["vendor"] = info.get(r["scac"])
                return self._json({"lines": rows, "scac_map": cfg.get("scac_map", {})})
            if path == "/api/settings":
                return self._json({
                    "thresholds": {**DEFAULTS, **cfg.get("thresholds", {})},
                    "email": {k: v for k, v in (cfg.get("email") or {}).items() if k in ("mode", "to", "cc", "critical_to", "escalate_to", "summary_to", "from", "smtp_host", "smtp_port")},
                    "group_emails": cfg.get("group_emails") or {},
                    "groups": [r[0] for r in conn.execute("SELECT DISTINCT group_name FROM bookings WHERE group_name IS NOT NULL AND group_name!='' ORDER BY group_name")],
                    "sms": {k: v for k, v in (cfg.get("sms") or {}).items() if k in ("mode", "channel", "from", "to")},
                    "map": cfg.get("map", {}), "scac_map": cfg.get("scac_map", {}), "provider": cfg.get("provider"),
                    "secrets_present": {"vendor_api_key": bool(os.environ.get("TERMINAL49_API_KEY")),
                                        "smtp_login": bool(os.environ.get("SMTP_USER") and os.environ.get("SMTP_PASSWORD")),
                                        "twilio": bool(os.environ.get("TWILIO_ACCOUNT_SID") and os.environ.get("TWILIO_AUTH_TOKEN")),
                                        "webhook_secret": bool(os.environ.get("TERMINAL49_WEBHOOK_SECRET")),
                                        "dashboard_password": bool(os.environ.get("DASHBOARD_PASSWORD"))}})
            if path == "/api/template.xlsx":
                tpl = os.path.join(root, "tracking_report_template.xlsx")
                if not os.path.isfile(tpl):
                    from .template import build
                    build(tpl)
                with open(tpl, "rb") as f:
                    return self._send(f.read(), 200, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                      {"Content-Disposition": 'attachment; filename="tracking_report_template.xlsx"'})
            if path == "/api/sync/status":
                return self._json(JOB)
            if path == "/api/health":
                return self._json({
                    "provider": cfg.get("provider"), "bookings": conn.execute("SELECT COUNT(*) FROM bookings").fetchone()[0],
                    "last_sync": conn.execute("SELECT MAX(last_sync) FROM bookings").fetchone()[0],
                    "line_checked_at": conn.execute("SELECT MIN(line_checked_at) FROM bookings WHERE closed=0").fetchone()[0],
                    "live_vessel_positions": bool(conn.execute("SELECT MAX(routing_enabled) FROM bookings").fetchone()[0])
                                             or conn.execute("SELECT COUNT(*) FROM vessels WHERE position_ts >= ?", (iso(datetime.now() - timedelta(hours=48)),)).fetchone()[0] > 0,
                    "vessel_api": _vessel_api_status(conn, cfg, db_path),
                    "email_mode": (cfg.get("email") or {}).get("mode", "dry-run"),
                    "tracking_requests": _rows(conn.execute("SELECT status, COUNT(*) n FROM tracking_requests GROUP BY status")),
                    "webhook": {"secret_configured": bool(os.environ.get("TERMINAL49_WEBHOOK_SECRET")),
                                "last": (_rows(conn.execute("SELECT received_at, event, valid FROM webhook_log ORDER BY id DESC LIMIT 1")) or [None])[0]},
                    "sync": JOB, "not_found": _rows(conn.execute("SELECT booking_no FROM bookings WHERE closed=0 AND provider_ref IS NULL"))})
            if path.startswith("/api/export/"):
                return self._export(conn, path.rsplit("/", 1)[1])
            return self._fail("Not found", 404)

        def _export(self, conn, name):
            stamp = datetime.now().strftime("%Y%m%d")
            if name == "shipments.csv":
                cols = ["booking_no", "bl_no", "liner", "pol", "pod", "country", "n_containers", "status", "vessel", "voyage", "etd_pol", "eta_pod",
                        "eta_pod_original", "last_sync"]
                rows = _rows(conn.execute("SELECT * FROM bookings ORDER BY eta_pod"))
            elif name == "containers.csv":
                cols = ["container_no", "booking_no", "liner", "pol", "pod", "size", "ctype", "status", "vessel", "voyage", "eta_pod", "pickup_lfd", "seal", "weight_kg"]
                rows = _rows(conn.execute("SELECT c.*, b.booking_no, b.liner, b.pol, b.pod, b.vessel, b.voyage, b.eta_pod FROM containers c JOIN bookings b ON b.id=c.booking_id ORDER BY b.eta_pod"))
            elif name == "events.csv":
                cols = ["booking_no", "container_no", "ts", "planned", "type", "location", "vessel", "voyage", "raw_name", "data_source"]
                rows = _rows(conn.execute("SELECT e.*, b.booking_no FROM events e JOIN bookings b ON b.id=e.booking_id ORDER BY b.booking_no, e.ts"))
            elif name == "vessel_positions.csv":
                cols = ["vessel", "imo", "ts", "lat", "lon", "speed_knots", "course", "heading", "navstat", "src", "zone", "destination",
                        "eta_ais", "eta_predicted", "distance_remaining", "draught"]
                rows = _rows(conn.execute("SELECT p.*, v.name vessel FROM vessel_positions p LEFT JOIN vessels v ON v.imo=p.imo ORDER BY v.name, p.ts"))
            elif name == "alerts.csv":
                cols = ["booking_no", "severity", "status", "title", "detail", "action", "exposure", "created_at", "resolved_at", "ack_by", "ack_note"]
                rows = _rows(conn.execute("SELECT a.*, b.booking_no FROM alerts a JOIN bookings b ON b.id=a.booking_id ORDER BY a.created_at DESC"))
            else:
                return self._fail("Unknown export", 404)
            return self._send(_csv(rows, cols), 200, "text/csv; charset=utf-8",
                              {"Content-Disposition": 'attachment; filename="%s-%s.csv"' % (name[:-4], stamp)})

        def _booking(self, conn, bid):
            b = conn.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
            if not b:
                return self._fail("not found", 404)
            boxes = _rows(conn.execute("SELECT * FROM containers WHERE booking_id=?", (bid,)))
            for r in boxes:
                raw = json.loads(r.pop("info", None) or "{}")
                r["holds"], r["fees"] = _json_list(r["holds"]), _json_list(r["fees"])
                r["vendor_fields"] = {k: v for k, v in raw.items() if v not in (None, "", [], {}) and not isinstance(v, dict)}
            evs = _rows(conn.execute("SELECT * FROM events WHERE booking_id=? ORDER BY ts", (bid,)))
            for e in evs:
                e["location"] = tidy_port(e["location"])      # one spelling per port on screen
            codes = {x for x in [b["pol_locode"], b["pod_locode"]] + [e["locode"] for e in evs] if x}
            line = conn.execute("SELECT * FROM shipping_lines WHERE scac=?", (b["scac"],)).fetchone()
            line = json.loads(line["provided_data"]) if line and line["provided_data"] else {}
            if line.get("tracking_url"):
                line["tracking_url"] = line["tracking_url"].replace("${BLNUM}", b["bl_no"] or b["booking_no"])
            tr = conn.execute("SELECT * FROM tracking_requests WHERE booking_id=?", (bid,)).fetchone()
            terminals = {r["locode"]: {"name": r["name"], "terminals": _json_list(r["terminals"])}
                         for r in conn.execute("SELECT * FROM ports WHERE locode IN (%s)" % ",".join("?" * len(codes)), list(codes))} if codes else {}
            m = next((x for x in build_map(conn, datetime.now(), cfg)["bookings"] if x["id"] == bid), None)
            return self._json({
                "booking": dict(b), "shipment": json.loads(b["shipment_info"] or "{}"), "line": line,
                "tracking_request": dict(tr) if tr else None, "terminals": terminals, "map": m, "containers": boxes, "events": evs,
                "vessels": [_vessel_row(r) for r in _rows(conn.execute(
                    "SELECT * FROM vessels WHERE name IN (SELECT DISTINCT vessel FROM events WHERE booking_id=? AND vessel!='') OR imo=? OR name=?",
                    (bid, b["vessel_imo"], b["vessel"])))],
                "port_calls": _port_calls(conn, dict(b), evs),
                "legs": _legs(conn, dict(b), evs, cfg),
                "best_eta": _best_eta(conn, dict(b)),
                "eta_panel": _eta_panel(conn, dict(b), cfg),
                "vessel_positions": _rows(conn.execute(
                    "SELECT * FROM vessel_positions WHERE imo=(SELECT imo FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1) ORDER BY ts DESC LIMIT 200",
                    (b["vessel_imo"], b["vessel"], b["vessel_imo"]))),
                "eta_history": _rows(conn.execute("SELECT * FROM eta_history WHERE booking_id=? ORDER BY seen_at", (bid,))),
                "notes": _rows(conn.execute("SELECT * FROM notes WHERE booking_id=? ORDER BY created_at DESC", (bid,))),
                "alerts": _rows(conn.execute("SELECT * FROM alerts WHERE booking_id=? ORDER BY created_at DESC", (bid,)))})

        def _public_share(self, token):
            """No login. Unknown, expired and revoked links all give the same answer, and repeated bad guesses are slowed down."""
            who = self.client_address[0]
            now_t = time.time()
            recent = [t for t in BAD_LINKS.get(who, []) if now_t - t < 60]
            BAD_LINKS[who] = recent
            hdr = {"X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "origin"}
            if len(recent) >= 15:
                return self._json({"error": "Too many attempts. Try again in a minute."}, 429, extra=hdr)
            conn = connect(db_path)
            try:
                data = sharing.public_view(conn, token)
            finally:
                conn.close()
            if data is None:
                recent.append(now_t)
                time.sleep(0.3)
                return self._json({"error": sharing.NOT_VALID}, 404, extra=hdr)
            return self._json(data, extra=hdr)

        def _static(self, path, extra=None):
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            full = os.path.abspath(os.path.join(static_dir, rel))
            if not full.startswith(os.path.abspath(static_dir) + os.sep) or not os.path.isfile(full):
                return self._fail("not found", 404)
            with open(full, "rb") as f:
                data = f.read()
            self._send(data, 200, mimetypes.guess_type(full)[0] or "application/octet-stream", extra=extra)

    return H


def _port_calls(conn, b, evs):
    from . import portcalls
    v = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                     (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
    pos = _rows(conn.execute("SELECT ts, lat, lon FROM vessel_positions WHERE imo=? ORDER BY ts", (v["imo"],))) if v else []
    return portcalls.compute(b, evs, dict(v) if v else None, pos, datetime.now())


def _eta_panel(conn, b, cfg):
    from . import legs
    v = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                     (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
    pos = _rows(conn.execute("SELECT ts, speed_knots FROM vessel_positions WHERE imo=? ORDER BY ts", (v["imo"],))) if v else []
    pp = conn.execute("SELECT lat, lon FROM ports WHERE locode=? AND lat IS NOT NULL", (b["pod_locode"],)).fetchone() if b["pod_locode"] else None
    xy = (pp["lat"], pp["lon"]) if pp else legs.PORT_XY.get((b["pod_locode"] or "").upper())
    n = conn.execute("SELECT COUNT(*) FROM eta_history WHERE booking_id=?", (b["id"],)).fetchone()[0]
    return legs.eta_sources(b, dict(v) if v else None, pos, xy, max(0, n - 1), datetime.now(), bool((cfg.get("map") or {}).get("avoid_red_sea")))


def _best_eta(conn, b):
    from . import legs
    v = conn.execute("SELECT * FROM vessels WHERE imo=? OR name=? ORDER BY imo=? DESC LIMIT 1",
                     (b["vessel_imo"], b["vessel"], b["vessel_imo"])).fetchone() if (b["vessel_imo"] or b["vessel"]) else None
    return legs.best_eta(b, dict(v) if v else None, datetime.now())


def _legs(conn, b, evs, cfg):
    from . import legs
    names = {e["vessel"] for e in evs if e.get("vessel")} | {x for x in (b.get("vessel"),) if x}
    vessels, positions = {}, {}
    for n in names:
        v = conn.execute("SELECT * FROM vessels WHERE name=? OR imo=? ORDER BY imo=? DESC LIMIT 1", (n, b.get("vessel_imo") if n == b.get("vessel") else "", b.get("vessel_imo") or "")).fetchone()
        if v:
            vessels[n] = dict(v)
            positions[v["imo"]] = _rows(conn.execute("SELECT ts, speed_knots FROM vessel_positions WHERE imo=? ORDER BY ts", (v["imo"],)))
    port_xy = {r["locode"]: (r["lat"], r["lon"]) for r in conn.execute("SELECT locode, lat, lon FROM ports WHERE lat IS NOT NULL")}
    return legs.compute(b, evs, vessels, positions, port_xy, datetime.now(), bool((cfg.get("map") or {}).get("avoid_red_sea")))


def _vessel_row(v: dict) -> dict:
    from .vesselpos import navstat_name, ship_type_name
    ts = parse(v.get("position_ts"))
    v["age_h"] = round((datetime.now() - ts).total_seconds() / 3600, 1) if ts else None
    v["navstat_name"] = navstat_name(v.get("navstat"))
    v["type_name"] = ship_type_name(v.get("ship_type"))
    if v.get("draught") and v.get("max_draught"):
        v["load_pct"] = round(100 * v["draught"] / v["max_draught"])
    return v


def _vessel_list(conn, cfg, db_path):
    from . import vesselpos
    out = []
    active = {x["imo"] for x in vesselpos.active_vessels(conn)}
    for r in conn.execute("SELECT * FROM vessels ORDER BY name"):
        v = _vessel_row(dict(r))
        v["active"] = v["imo"] in active
        v["n_positions"] = conn.execute("SELECT COUNT(*) FROM vessel_positions WHERE imo=?", (v["imo"],)).fetchone()[0]
        v["bookings"] = [x["booking_no"] for x in conn.execute("SELECT booking_no FROM bookings WHERE closed=0 AND (vessel_imo=? OR vessel=?)", (v["imo"], v["name"]))]
        out.append(v)
    unread = [{"imo": v["imo"], "name": v["name"], "destination": v["destination"], "dest_locode": v.get("dest_locode")}
              for v in out if v.get("destination") and not v.get("dest_name") and (v["active"] or v["bookings"])]
    return {"vessels": out, "api": _vessel_api_status(conn, cfg, db_path), "unread_destinations": unread}


def _vessel_api_status(conn, cfg, db_path):
    from . import vesselpos
    st = vesselpos.load_state(db_path)
    ships = vesselpos.active_vessels(conn)
    from . import datadocked
    ds, dc = datadocked.load_state(db_path), datadocked.settings(cfg)
    dd = {"configured": bool(os.environ.get("DATADOCKED_API_KEY")), "credits": ds.get("credits"), "period_end": ds.get("period_end"),
          "blocked": ds.get("blocked"), "last_poll": ds.get("last_poll", {}), "near_port_hours": dc["near_port_hours"],
          "normal_hours": dc["normal_hours"], "far_hours": dc["far_hours"], "reserve_credits": dc["reserve_credits"],
          "stretch": round(datadocked.stretch(ds, len(ships), datetime.now(), dc), 2)}
    lp = dict(st.get("last_poll", {}))
    for k, t in dd["last_poll"].items():               # newest poll of each ship from either source
        if t and (not lp.get(k) or t > lp[k]):
            lp[k] = t
    return {"datadocked": dd, "zylalabs_configured": bool(os.environ.get("ZYLALABS_API_KEY")),
            "configured": bool(os.environ.get("ZYLALABS_API_KEY")) or dd["configured"], "remaining": st.get("remaining"), "limit": st.get("limit"),
            "used": st.get("used"), "period_end": st.get("period_end"), "blocked": st.get("blocked"),
            "gap_minutes": round(vesselpos.min_gap_minutes(st, len(ships), datetime.now(), cfg.get("zylalabs") or {})),
            "last_poll": lp, "active_vessels": len(ships)}


def _teach_destination(conn, d):
    """'This destination text means this port': saved once, then every ship that writes it is read correctly."""
    import re
    from . import destinations, vesselpos
    raw = destinations.norm(d.get("raw"))
    code = re.sub(r"[^A-Z]", "", str(d.get("code") or "").upper())
    if not raw:
        raise actions.ActionError("The destination text is missing")
    if len(code) != 5:
        raise actions.ActionError("A port code has 5 letters, for example GHTEM (Tema) or INCCU (Kolkata)")
    conn.execute("INSERT INTO dest_aliases(raw, locode, added_at) VALUES (?,?,?) ON CONFLICT(raw) DO UPDATE SET locode=excluded.locode,"
                 " added_at=excluded.added_at", (raw, code, iso(datetime.now())))
    destinations.apply_all(conn)
    vesselpos.vessel_only_sync(conn)
    return {"ok": True, "raw": raw, "code": code, "name": destinations.name_of(conn, code)}


_vessel_lock = threading.Lock()


def _refresh_vessels(conn, cfg, db_path):
    """'Refresh vessels' button: every active ship's position now (one paid Zylalabs call per ship). Containers are not touched."""
    from . import vesselpos
    if not os.environ.get("ZYLALABS_API_KEY") and not os.environ.get("DATADOCKED_API_KEY"):
        raise actions.ActionError("No vessel data source: add DATADOCKED_API_KEY (or ZYLALABS_API_KEY) to .env")
    if not _vessel_lock.acquire(blocking=False):
        raise actions.ActionError("A vessel refresh is already running")
    try:
        res = vesselpos.poll_all(conn, db_path, cfg or {}, datetime.now(), force=True, log=lambda m: None)
        if res.get("skipped"):
            raise actions.ActionError(res["skipped"])
        vesselpos.confirm_departures(conn, log=lambda m: None)
        conn.commit()
        return res
    finally:
        _vessel_lock.release()


def _poll_one(conn, cfg, db_path, imo):
    """Manual refresh of one ship. Costs one paid call, so it is only done on request."""
    from . import vesselpos
    key = os.environ.get("ZYLALABS_API_KEY", "")
    v = conn.execute("SELECT * FROM vessels WHERE imo=?", (imo,)).fetchone()
    if not v or not v["mmsi"]:
        raise actions.ActionError("Unknown vessel or no MMSI known")
    if os.environ.get("DATADOCKED_API_KEY"):           # main source: 1 credit
        from . import datadocked
        try:
            r = datadocked.poll_one(conn, db_path, dict(v))
        except datadocked.DDError as e:
            raise actions.ActionError(str(e))
        vesselpos.confirm_departures(conn, log=lambda m: None)
        vesselpos.vessel_only_sync(conn)
        return {"ok": True, "new_position": bool(r["new"]), "source": "Data Docked", "credits": r["credits"]}
    if not key:
        raise actions.ActionError("No vessel data source: add DATADOCKED_API_KEY (or ZYLALABS_API_KEY) to .env")
    st = vesselpos.load_state(db_path)
    if st.get("blocked"):
        raise actions.ActionError("Vessel polling is stopped: %s" % st["blocked"])
    try:
        r = vesselpos.poll_vessel(conn, vesselpos.Client(key), dict(v), datetime.now(), st, log=lambda m: None)
    except vesselpos.ZylaError as e:
        raise actions.ActionError(str(e))
    st.setdefault("last_poll", {})[imo] = iso(datetime.now())
    vesselpos.save_state(db_path, st)
    vesselpos.confirm_departures(conn, log=lambda m: None)
    vesselpos.vessel_only_sync(conn)
    return {"ok": True, "new_position": bool(r["new"]), "paid_calls": r["paid"], "remaining": st.get("remaining")}


def serve(db_path: str, static_dir: str, port: int, cfg: dict = None, host: str = "127.0.0.1"):
    if host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("DASHBOARD_PASSWORD"):
        raise SystemExit("Refusing to listen on %s without a login. Set DASHBOARD_PASSWORD in .env first." % host)
    srv = ThreadingHTTPServer((host, port), make_handler(db_path, static_dir, cfg))
    print("Dashboard on http://%s:%d  (Ctrl+C to stop)%s" % (host, port, "  login required" if os.environ.get("DASHBOARD_PASSWORD") else ""))
    srv.serve_forever()
