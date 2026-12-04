"""Command line: python -m tracker <command>"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime

from . import alerts, ingest
from .db import connect, iso
from .importer import import_file
from .providers import get_provider

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_env(path=None) -> None:
    """Read secrets (API keys, email password) from .env into the environment.

    A variable already set in the terminal wins over the file. The .env file is git-ignored
    and never read by anything except this function.
    """
    path = path or os.path.join(ROOT, ".env")
    if not os.path.isfile(path):
        return
    if os.stat(path).st_mode & 0o077:
        print("warning: .env can be read by other users. Fix with:  chmod 600 .env", file=sys.stderr)
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_config(path=None) -> dict:
    load_env()
    path = path or os.path.join(ROOT, "config.json")
    if not os.path.exists(path):
        path = os.path.join(ROOT, "config.example.json")
    with open(path) as f:
        cfg = json.load(f)
    cfg["_path"] = path
    cfg["_scac"] = {re.sub(r"[^a-z0-9]", "", k.lower()): v for k, v in cfg.get("scac_map", {}).items()}
    return cfg


def db_path(cfg, override=None) -> str:
    p = override or cfg.get("db_path", "data/tracker.db")
    return p if os.path.isabs(p) else os.path.join(ROOT, p)


def run(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tracker", description="Container tracking: import, sync, alert, serve")
    ap.add_argument("--config")
    ap.add_argument("--db")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("import", help="load the tracking report (.xlsx or .csv)")
    p.add_argument("file")
    p = sub.add_parser("sync", help="ask the tracking vendor for the latest on every open booking")
    p.add_argument("--provider")
    p = sub.add_parser("alerts", help="evaluate rules and email new problems")
    p.add_argument("--no-send", action="store_true")
    p = sub.add_parser("digest", help="send the daily summary email")
    p.add_argument("--no-send", action="store_true")
    p = sub.add_parser("serve", help="start the dashboard API")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--host", default="127.0.0.1", help="use 0.0.0.0 only behind a proxy with a login; needed to receive webhooks")
    p = sub.add_parser("add", help="add one booking by hand")
    p.add_argument("--booking", required=True)
    p.add_argument("--liner", required=True, help="shipping line, e.g. MAERSK")
    p.add_argument("--pod", help='destination, e.g. "Casablanca, Morocco"')
    p.add_argument("--containers", type=int, default=1)
    p.add_argument("--bl")
    sub.add_parser("portal", help="add every shipment found in your TimeToCargo account that we do not have yet, then sync them")
    p = sub.add_parser("track", help="stop or resume vendor tracking of one booking (stopping saves trial quota)")
    p.add_argument("action", choices=["stop", "resume"])
    p.add_argument("--booking", required=True)
    p = sub.add_parser("webhook", help="let the vendor push changes to us instead of waiting for the next sync")
    p.add_argument("action", choices=["list", "register", "delete"])
    p.add_argument("--url", help="public https URL ending in /webhooks/terminal49")
    p.add_argument("--id", help="webhook id, for delete")
    sub.add_parser("testmail", help="send a test email to the configured recipients")
    p = sub.add_parser("vessels", help="fetch live ship positions and details (Zylalabs Vessel Geo Tracker, needs ZYLALABS_API_KEY)")
    p.add_argument("--force", action="store_true", help="poll every ship now, ignoring the minimum gap")
    p = sub.add_parser("cycle", help="do whatever is due: sync, alert emails, daily digest (run this from a scheduler)")
    p.add_argument("--dry-run", action="store_true", help="send no email and remember nothing")
    p.add_argument("--force", action="store_true", help="sync now even if one ran recently")
    p = sub.add_parser("vesselapi", help="compare VesselAPI (free plan) with Zylalabs on the ships of your open shipments")
    p.add_argument("--budget", type=int, default=100, help="most calls to use this month (free plan is 150)")
    sub.add_parser("compare", help="compare the line's ETA with the ship's own AIS ETA, and score both once ships arrive")
    sub.add_parser("status", help="show what is in the database")
    sub.add_parser("template", help="write tracking_report_template.xlsx for the team to fill in")
    p = sub.add_parser("probe", help="test a real vendor with one B/L before trusting it")
    p.add_argument("provider")
    p.add_argument("--bl", help="Bill of Lading number")
    p.add_argument("--booking", help="Booking number (use when there is no B/L yet)")
    p.add_argument("--scac", required=True)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)

    if a.cmd == "template":
        from .template import build
        build(os.path.join(ROOT, "tracking_report_template.xlsx"))
        print("wrote tracking_report_template.xlsx")
        return 0
    if a.cmd == "probe":
        from .providers.base import Reference
        if not (a.bl or a.booking):
            print("Give --booking <number> or --bl <number>")
            return 2
        prov = get_provider(a.provider, cfg)
        ref = Reference(booking_id=0, booking_no=a.booking or a.bl, bl_no=a.bl, scac=a.scac)
        print("tracking by", ref.kind_and_number[0].replace("_", " "), ref.kind_and_number[1])
        res = prov.fetch(ref, datetime.now())
        print("found:", res.found, res.message)
        print("ETD:", res.etd_pol, " ETA:", res.eta_pod, " vessel:", res.vessel, " containers:", res.container_nos)
        for e in sorted(res.events, key=lambda e: e.ts):
            print("  %s  %-14s %-18s %s %s" % (e.ts.strftime("%Y-%m-%d %H:%M"), e.type, e.location, "(planned)" if e.planned else "", e.detail))
        return 0

    dbp = db_path(cfg, a.db)
    conn = connect(dbp)
    if a.cmd == "track":
        row = conn.execute("SELECT provider_ref FROM bookings WHERE booking_no=?", (a.booking,)).fetchone()
        if not row or not row["provider_ref"]:
            print("No synced booking %s. Run sync first." % a.booking)
            return 2
        prov = get_provider(cfg.get("provider", "terminal49"), cfg)
        print((prov.stop_tracking if a.action == "stop" else prov.resume_tracking)(row["provider_ref"]))
        if a.action == "stop":
            conn.execute("UPDATE bookings SET closed=1 WHERE booking_no=?", (a.booking,))
        else:
            conn.execute("UPDATE bookings SET closed=0 WHERE booking_no=?", (a.booking,))
        conn.commit()
        return 0
    if a.cmd == "webhook":
        prov = get_provider(cfg.get("provider", "terminal49"), cfg)
        if a.action == "list":
            for w in prov.list_webhooks():
                print(w["id"], w["url"], "active" if w["active"] else "off")
        elif a.action == "register":
            if not (a.url or "").startswith("https://"):
                print("Give --url with a public https address, for example https://tracker.yourcompany.com/webhooks/terminal49")
                return 2
            wid, secret = prov.register_webhook(a.url)
            print("registered", wid)
            print("Put this in .env as TERMINAL49_WEBHOOK_SECRET (shown once):", secret)
        else:
            prov.delete_webhook(a.id)
            print("deleted")
        return 0
    if a.cmd == "import":
        print(import_file(conn, a.file, cfg["_scac"]))
    elif a.cmd == "add":
        from .importer import split_pod
        liner_key = re.sub(r"[^a-z0-9]", "", a.liner.lower())
        scac = cfg["_scac"].get(liner_key)
        if not scac:
            print("No shipping line code for '%s'. Add it under scac_map in config.json." % a.liner)
            return 2
        port, country = split_pod(a.pod or "")
        conn.execute("INSERT INTO bookings(booking_no, bl_no, liner, scac, pol, pod, country, n_containers, updated_at)"
                     " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(booking_no) DO UPDATE SET bl_no=COALESCE(excluded.bl_no,bl_no),"
                     " liner=excluded.liner, scac=excluded.scac, pod=COALESCE(excluded.pod,pod), n_containers=excluded.n_containers",
                     (a.booking, a.bl, a.liner.upper(), scac, None, port or None, country or None, a.containers, iso(datetime.now())))
        conn.commit()
        print("saved booking %s (%s, code %s)" % (a.booking, a.liner.upper(), scac))
    elif a.cmd == "portal":
        from . import portal
        r = portal.import_new(conn, cfg, get_provider("timetocargo", cfg))
        print("added %d new shipment(s) from the portal" % len(r["added"]))
    elif a.cmd == "sync":
        print(ingest.sync(conn, get_provider(a.provider or cfg.get("provider", "terminal49"), cfg)))
    elif a.cmd == "alerts":
        print(alerts.refresh_alerts(conn, datetime.now(), alerts.settings(cfg)))
        print(alerts.compose_alert_email(conn) and ("pending: " + alerts.compose_alert_email(conn)[0]) or "no new alerts")
        if not a.no_send:
            print(alerts.send_new_alerts(conn, cfg, ROOT))
    elif a.cmd == "digest":
        subj, text, html = alerts.compose_digest(conn, datetime.now())
        print(subj)
        if not a.no_send:
            print(alerts.send_email(cfg, subj, text, html, root=ROOT))
    elif a.cmd == "compare":
        from . import compare
        print(compare.text_report(compare.compute(conn)))
    elif a.cmd == "vesselapi":
        from . import vesselapi
        key = os.environ.get("VESSELAPI_API_KEY", "")
        if not key:
            print("VESSELAPI_API_KEY is not set in .env")
            return 2
        try:
            rows = vesselapi.compare(conn, dbp, vesselapi.Client(key), budget=a.budget)
        except vesselapi.VesselApiError as e:
            print("stopped:", e)
            return 2
        age = lambda h: "-" if h is None else ("%.0fh" % h if h < 48 else "%.1fd" % (h / 24))
        print("%-22s %-14s %-14s %s" % ("ship", "Zylalabs", "VesselAPI", "apart"))
        for r in rows:
            za = "%s %s" % (age(r["zyla_age_h"]), (r["zyla"] or {}).get("src") or "") if r["zyla"] else "none"
            va = age(r["vesselapi_age_h"]) if r["vesselapi"] else ("error" if r["error"] else "none")
            print("%-22s %-14s %-14s %s" % (r["name"][:22], za, va, ("%s nm" % r["apart_nm"]) if "apart_nm" in r else ""))
        print(vesselapi.summarize(rows))
    elif a.cmd == "vessels":
        from . import vesselpos
        print(vesselpos.poll_all(conn, dbp, cfg, force=a.force))
        print("departures confirmed by AIS:", vesselpos.confirm_departures(conn))
    elif a.cmd == "cycle":
        from . import schedule
        def say(m):
            print("%s  %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), m), flush=True)
        schedule.run_cycle(cfg, dbp, ROOT, get_provider, dry_run=a.dry_run, force=a.force, log=say)
    elif a.cmd == "serve":
        from .server import serve
        serve(dbp, os.path.join(ROOT, "dashboard"), a.port, cfg, a.host)
    elif a.cmd == "testmail":
        subj, text, html = alerts.compose_digest(conn, datetime.now())
        note = "This is a test of the container tracking email. No action needed."
        html = "<p style='font-family:Segoe UI,Arial,sans-serif;background:#e4ebfc;padding:10px 14px;border-radius:8px;max-width:720px'><b>TEST.</b> %s</p>%s" % (note, html)
        print(alerts.send_email(cfg, "[TEST] " + subj, note + "\n\n" + text, html, root=ROOT))
    elif a.cmd == "status":
        for r in conn.execute("SELECT status, COUNT(*) n, SUM(n_containers) c FROM bookings GROUP BY status"):
            print("%-16s %3d bookings %4s containers" % (r["status"] or "(none)", r["n"], r["c"] or 0))
        print("open alerts:", conn.execute("SELECT COUNT(*) FROM alerts WHERE status IN ('new','sent')").fetchone()[0])
    return 0


def main():
    sys.exit(run())
