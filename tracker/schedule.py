"""Unattended runs: one short job that a scheduler (launchd, cron, systemd timer) starts every ~30 minutes.

Each run decides what is due, so a missed run (computer asleep) simply catches up on the next one:
  1. sync     every `sync_hours` (default 4) ask the tracking vendor for the latest on every open booking
     vessels  then fetch live ship positions (each ship at most once per `zylalabs.min_gap_minutes`)
  2. alerts   right after every sync: evaluate the rules and email NEW problems only (duplicates are suppressed)
  3. summary  the one-page summary is rebuilt every `summary_hours` (default 6)
  4. digest   the morning emails go out once a day, only during the `digest_hour` hour (default 8:00-8:59, local time);
              a day the computer is asleep for that whole hour gets no email (no late mail in the afternoon)

State lives in data/schedule_state.json; a lock stops two runs overlapping.
Settings (config.json):  "schedule": {"sync_hours": 4, "summary_hours": 6, "digest_hour": 8}
"""
import fcntl
import json
import os
import traceback
from datetime import datetime, timedelta
from typing import Callable, Dict, Optional

from . import alerts, ingest, insights, report
from .db import connect, iso, parse

DEFAULTS = {"sync_hours": 4, "summary_hours": 6, "digest_hour": 8}


def _state_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(os.path.abspath(db_path)), "schedule_state.json")


def load_state(db_path: str) -> Dict:
    try:
        with open(_state_path(db_path), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(db_path: str, st: Dict) -> None:
    p = _state_path(db_path)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, indent=1)
    os.replace(tmp, p)


def due(st: Dict, now: datetime, sched: Dict) -> Dict[str, bool]:
    last_sync = parse(st.get("last_sync"))
    last_digest = parse(st.get("last_digest"))
    sync_due = last_sync is None or now - last_sync >= timedelta(hours=float(sched["sync_hours"]))
    digest_due = now.hour == int(sched["digest_hour"]) and (last_digest is None or last_digest.date() < now.date())
    last_sum = parse(st.get("last_summary"))
    summary_due = last_sum is None or now - last_sum >= timedelta(hours=float(sched["summary_hours"])) or digest_due
    return {"sync": sync_due, "digest": digest_due, "summary": summary_due}


def run_cycle(cfg: dict, db_path: str, root: str, get_provider: Callable, now: Optional[datetime] = None,
              dry_run: bool = False, force: bool = False, log: Callable[[str], None] = print) -> Dict:
    """Do whatever is due. Never raises: a failure is logged, remembered, and retried on the next run."""
    now = now or datetime.now()
    sched = dict(DEFAULTS, **(cfg.get("schedule") or {}))
    lock = open(os.path.join(os.path.dirname(os.path.abspath(db_path)), "schedule.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another run is still going; skipping")
        return {"skipped": "locked"}
    result: Dict = {}
    try:
        st = load_state(db_path)
        d = due(st, now, sched)
        if force:
            d = dict(d, sync=True)
        conn = connect(db_path)
        try:
            if d["sync"]:
                try:
                    if cfg.get("provider") == "timetocargo" and not dry_run:
                        from . import portal
                        result["portal"] = portal.import_new(conn, cfg, get_provider("timetocargo", cfg), log=log)
                except Exception as e:                       # never stop the sync because the portal list failed
                    result["portal_error"] = str(e)
                    log("portal list failed: %s" % e)
                try:
                    result["sync"] = ingest.sync(conn, get_provider(cfg.get("provider", "terminal49"), cfg))
                    if not dry_run:
                        st["last_sync"] = iso(now)
                    st.pop("last_error", None)
                    log("sync: %s" % result["sync"])
                except Exception as e:
                    st["last_error"] = "%s: %s" % (iso(now), e)
                    result["sync_error"] = str(e)
                    log("sync failed: %s" % e)
                    log(traceback.format_exc())
                try:
                    if not dry_run:
                        from . import vesselids
                        result["ship_lookup"] = vesselids.lookup_new_ships(conn, cfg, db_path, now) or {"saved": []}
                        if result["ship_lookup"]["saved"]:
                            log("ship numbers found automatically for: %s" % ", ".join(result["ship_lookup"]["saved"]))
                except Exception as e:                           # a failed lookup never stops the cycle
                    result["ship_lookup_error"] = str(e)
                    log("ship lookup failed: %s" % e)
                try:
                    from . import vesselpos
                    result["vessels"] = vesselpos.poll_all(conn, db_path, cfg, now, log=log)
                    result["ais_departures"] = vesselpos.confirm_departures(conn, now, log=log)
                    log("vessels: %s" % result["vessels"])
                except Exception as e:
                    result["vessels_error"] = str(e)
                    log("vessel positions failed: %s" % e)
                try:
                    result["alerts"] = alerts.refresh_alerts(conn, now, alerts.settings(cfg))
                    if not dry_run:
                        result["alerts_sent"] = alerts.send_new_alerts(conn, cfg, root)
                        result["escalation"] = alerts.escalate(conn, cfg, now, root)
                        try:
                            from . import notify
                            result["buyer_updates"] = notify.buyer_updates(conn, cfg, root, now)
                        except Exception as e:
                            result["buyer_updates_error"] = str(e)
                            log("buyer updates failed: %s" % e)
                        try:
                            from . import notify
                            result["texts"] = notify.critical_text(conn, cfg, root)
                        except Exception as e:               # a failed text never stops the cycle
                            result["texts_error"] = str(e)
                            log("text message failed: %s" % e)
                    log("alerts: %s sent: %s" % (result["alerts"], result.get("alerts_sent")))
                except Exception as e:
                    result["alerts_error"] = str(e)
                    log("alerts failed: %s" % e)
            if d["summary"] and not dry_run:
                try:
                    insights.summary_cached(conn, now, db_path, cfg.get("thresholds"), float(sched["summary_hours"]), fresh=True)
                    st["last_summary"] = iso(now)
                    log("summary rebuilt")
                except Exception as e:
                    result["summary_build_error"] = str(e)
                    log("summary rebuild failed: %s" % e)
            if d["digest"]:
                try:
                    subj, text, html = alerts.compose_digest(conn, now)
                    if dry_run:
                        log("digest (not sent, dry run): %s" % subj)
                    else:
                        result["digest"] = alerts.send_email(cfg, subj, text, html, root=root)
                        st["last_digest"] = iso(now)
                        log("digest: %s" % result["digest"])
                except Exception as e:
                    result["digest_error"] = str(e)
                    log("digest failed: %s" % e)
            if d["digest"] and not dry_run and (cfg.get("email") or {}).get("summary_to"):
                try:
                    subj, text, html = insights.summary_email(conn, now)
                    result["summary"] = alerts.send_email(cfg, subj, text, html, root=root, to_override=cfg["email"]["summary_to"],
                                                          attachments=[report.attachment(conn, now)])
                    log("ceo summary: %s" % result["summary"])
                except Exception as e:
                    result["summary_error"] = str(e)
                    log("ceo summary failed: %s" % e)
            if not (d["sync"] or d["digest"]):
                log("nothing due (next sync in %.1f h)" % max(0, float(sched["sync_hours"]) - (now - parse(st["last_sync"])).total_seconds() / 3600))
        finally:
            conn.close()
        if not dry_run:
            st["last_run"] = iso(now)
            save_state(db_path, st)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    return result
