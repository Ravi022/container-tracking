"""Polls the tracking vendor for every open booking and stores what comes back."""
from __future__ import annotations

import json
from datetime import datetime
from typing import Dict, List

from .db import iso, parse, tidy_port  # noqa: F401  (tidy_port re-exported)

from .providers.base import (ARRIVED_TS, DEPARTED_TS, DISCHARGED_TS, GATE_OUT_POD, LOADED_TS, STATE_BY_EVENT,
                             ProviderError, Reference, TrackingProvider)


VENDOR_SOURCES = {"terminal49", "timetocargo", "mock"}          # event sources that come from a tracking vendor


def derive_state(events: List[dict]) -> str:
    """Latest event that has actually happened decides the status."""
    done = sorted((e for e in events if not e["planned"]), key=lambda e: e["ts"])
    state = None
    for e in done:
        state = STATE_BY_EVENT.get(e["type"], state)
    return state or ""


def hub_waiting(events: List[dict], now: datetime):
    """(hub name, days waiting) for the box that has waited longest at a transshipment port right now.

    Judged box by box. A box stops waiting once it is loaded on the onward vessel (many lines never send
    a separate "departed" event for the hub), so it must not keep raising alerts while it is already on board.
    """
    by_box: Dict[str, List[dict]] = {}
    for e in sorted((e for e in events if not e["planned"]), key=lambda e: e["ts"]):
        by_box.setdefault(e.get("container_no") or "", []).append(e)
    worst = (None, 0.0)
    done_types = {"ARRIVED_POD", "DISCHARGED_POD", "GATE_OUT_POD", "ARRIVED_INLAND", "EMPTY_IN"}
    for evs in by_box.values():
        if any(e["type"] in done_types for e in evs):
            continue        # the box reached its destination; a later "discharged at hub" is the line mislabelling the POD terminal
        arrived = None
        for e in evs:
            if e["type"] in (ARRIVED_TS, DISCHARGED_TS):
                arrived = arrived or e
            elif e["type"] in (DEPARTED_TS, LOADED_TS):
                arrived = None
        if arrived:
            days = (now - parse(arrived["ts"])).total_seconds() / 86400
            if days > worst[1]:
                worst = (arrived["location"], days)
    return worst


def _reference(conn, b) -> Reference:
    boxes = [r["container_no"] for r in conn.execute("SELECT container_no FROM containers WHERE booking_id=?", (b["id"],))]
    return Reference(
        booking_id=b["id"], booking_no=b["booking_no"], bl_no=b["bl_no"], scac=b["scac"],
        container_nos=boxes, provider_ref=b["provider_ref"],
        hints={"etd_pol": parse(b["etd_pol"]), "eta_pod": parse(b["eta_pod"]), "pol": b["pol"], "pod": b["pod"],
               "n_containers": b["n_containers"]})


def _store(conn, b, res, provider, now) -> None:
    """Write everything the vendor returned for one booking."""
    if res.container_nos and len(res.container_nos) != (b["n_containers"] or 0):
        # the vendor lists the real boxes: trust it over the number typed in the report
        conn.execute("UPDATE bookings SET n_containers=? WHERE id=?", (len(res.container_nos), b["id"]))
    for c in res.container_nos:
        i = res.container_info.get(c, {})
        conn.execute("INSERT OR IGNORE INTO containers(booking_id, container_no) VALUES (?,?)", (b["id"], c))
        conn.execute(
            "UPDATE containers SET size=?, ctype=?, status=?, available=?, pickup_lfd=?, holds=?, fees=?, seal=?, weight_kg=?,"
            " pod_arrived_at=?, pod_discharged_at=?, full_out_at=?, terminal_location=?, info=? WHERE booking_id=? AND container_no=?",
            (i.get("size"), i.get("ctype"), i.get("status"), None if i.get("available") is None else int(bool(i["available"])),
             i.get("last_free_day"), json.dumps(i.get("holds") or []), json.dumps(i.get("fees") or []), i.get("seal"),
             i.get("weight_kg"), i.get("pod_arrived_at"), i.get("pod_discharged_at"), i.get("full_out_at"),
             i.get("terminal_location"), json.dumps(i.get("raw") or {}), b["id"], c))
    # the vendor is the source of truth for its own events: replace them so corrections and cancellations show up
    # (events of another tracking vendor go too, so switching vendors never leaves two copies of the same journey;
    #  ship-position (ais) and imported plan events are kept)
    vendors = sorted({provider.name} | VENDOR_SOURCES)
    conn.execute("DELETE FROM events WHERE booking_id=? AND source IN (%s)" % ",".join("?" * len(vendors)), [b["id"]] + vendors)
    for e in res.events:
        conn.execute(
            "INSERT OR IGNORE INTO events(booking_id, container_no, source, type, location, ts, planned, detail, vessel, voyage, locode, lat, lon,"
            " raw_name, data_source, tz, ts_utc) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (b["id"], e.container_no, provider.name, e.type, e.location, iso(e.ts), int(e.planned), e.detail,
             e.vessel, e.voyage, e.locode, e.lat, e.lon, e.raw_name, e.data_source, e.tz, e.ts_utc))
    for code, p in res.ports.items():
        conn.execute("INSERT INTO ports(locode,name,country,lat,lon,tz) VALUES (?,?,?,?,?,?) ON CONFLICT(locode) DO UPDATE SET"
                     " name=excluded.name, country=excluded.country, lat=excluded.lat, lon=excluded.lon, tz=excluded.tz",
                     (code, p.get("name"), p.get("country"), p.get("lat"), p.get("lon"), p.get("tz")))
    for code, terms in res.terminals.items():
        conn.execute("UPDATE ports SET terminals=? WHERE locode=?", (json.dumps(terms), code))
    if res.line.get("scac"):
        conn.execute("INSERT INTO shipping_lines(scac,name,tracking_url,provided_data,fetched_at) VALUES (?,?,?,?,?)"
                     " ON CONFLICT(scac) DO UPDATE SET name=excluded.name, tracking_url=excluded.tracking_url,"
                     " provided_data=excluded.provided_data, fetched_at=excluded.fetched_at",
                     (res.line["scac"], res.line.get("name"), res.line.get("tracking_url"), json.dumps(res.line), iso(now)))
    if res.line.get("scac") and not b["scac"]:          # added with the booking number only: keep the line the service found
        vend = str(res.line["scac"]).upper()
        ours = {"MAEI": "MAEU"}.get(vend, vend)
        known = conn.execute("SELECT liner FROM bookings WHERE scac=? AND liner IS NOT NULL AND liner<>scac AND id<>? LIMIT 1", (ours, b["id"])).fetchone()
        conn.execute("UPDATE bookings SET scac=?, liner=COALESCE(NULLIF(liner,''), ?) WHERE id=?",
                     (ours, known[0] if known else (res.line.get("name") or ours).upper(), b["id"]))
    tr = res.tracking_request
    if tr:
        conn.execute("INSERT INTO tracking_requests(booking_id,vendor_id,status,failed_reason,is_retrying,retry_count,created_at,updated_at)"
                     " VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(booking_id) DO UPDATE SET vendor_id=excluded.vendor_id, status=excluded.status,"
                     " failed_reason=excluded.failed_reason, is_retrying=excluded.is_retrying, retry_count=excluded.retry_count,"
                     " created_at=excluded.created_at, updated_at=excluded.updated_at",
                     (b["id"], tr.get("vendor_id"), tr.get("status"), tr.get("failed_reason"), int(bool(tr.get("is_retrying"))),
                      tr.get("retry_count"), tr.get("created_at"), tr.get("updated_at")))
    for v in res.vessels:
        conn.execute("INSERT INTO vessels(imo,name,mmsi,lat,lon,speed_knots,heading,position_ts,seen_at) VALUES (?,?,?,?,?,?,?,?,?)"
                     " ON CONFLICT(imo) DO UPDATE SET name=excluded.name, mmsi=excluded.mmsi, lat=COALESCE(excluded.lat,lat),"
                     " lon=COALESCE(excluded.lon,lon), speed_knots=COALESCE(excluded.speed_knots,speed_knots),"
                     " heading=COALESCE(excluded.heading,heading), position_ts=COALESCE(excluded.position_ts,position_ts), seen_at=excluded.seen_at",
                     (v["imo"], v.get("name"), v.get("mmsi"), v.get("lat"), v.get("lon"), v.get("speed_knots"),
                      v.get("heading"), v.get("position_ts"), iso(now)))
    for cno, gj in res.geojson.items():
        conn.execute("INSERT INTO routes(booking_id, container_no, geojson, fetched_at) VALUES (?,?,?,?)"
                     " ON CONFLICT(booking_id, container_no) DO UPDATE SET geojson=excluded.geojson, fetched_at=excluded.fetched_at",
                     (b["id"], cno, json.dumps(gj), iso(now)))
    pod_port = res.ports.get(res.pod_locode) if res.pod_locode else None
    if pod_port and pod_port.get("country"):
        conn.execute("UPDATE bookings SET country=? WHERE id=?", (pod_port["country"], b["id"]))   # country from the vendor, not from the report
    events = [dict(r) for r in conn.execute("SELECT * FROM events WHERE booking_id=? ORDER BY ts", (b["id"],))]
    state = derive_state(events)
    hub = next((e["location"] for e in events if e["type"] == ARRIVED_TS and e["location"]), None)
    last_ev = max((e["ts"] for e in events if not e["planned"]), default=None)
    eta, etd = iso(res.eta_pod) or b["eta_pod"], iso(res.etd_pol) or b["etd_pol"]
    if eta != b["eta_pod"] or etd != b["etd_pol"]:
        conn.execute("INSERT INTO eta_history(booking_id, seen_at, eta_pod, etd_pol) VALUES (?,?,?,?)", (b["id"], iso(now), eta, etd))
    # no original ETA from the vendor: the first ETA we saw becomes the original
    conn.execute(
        "UPDATE bookings SET eta_pod=?, etd_pol=?, eta_pod_original=COALESCE(eta_pod_original,?), etd_pol_original=COALESCE(etd_pol_original,?),"
        " pol=COALESCE(?,pol), pod=COALESCE(?,pod), pol_locode=COALESCE(?,pol_locode), pod_locode=COALESCE(?,pod_locode),"
        " vessel=COALESCE(?,vessel), vessel_imo=COALESCE(?,vessel_imo), voyage=COALESCE(?,voyage), provider_ref=COALESCE(?,provider_ref),"
        " status=?, status_source=?, hub=COALESCE(?,hub), shipment_info=?, line_checked_at=?, tracking_stopped=?, routing_enabled=?,"
        " last_sync=?, last_event_ts=?, closed=?, updated_at=? WHERE id=?",
        (eta, etd, iso(res.eta_pod_original) or b["eta_pod"] or eta, iso(res.etd_pol_original or res.etd_pol) or b["etd_pol"] or etd, tidy_port(res.pol), tidy_port(res.pod), res.pol_locode, res.pod_locode,
         res.vessel or None, res.vessel_imo, res.voyage or None, res.provider_ref, state or None,
         provider.name if state else None, tidy_port(hub) or None, json.dumps(res.shipment_info, default=str),
         iso(res.line_checked_at), res.tracking_stopped,
         None if res.routing_enabled is None else int(res.routing_enabled),
         iso(now), last_ev, int(state == "Delivered"), iso(now), b["id"]))


def sync(conn, provider: TrackingProvider, now: datetime = None, only: int = None) -> Dict[str, int]:
    now = now or datetime.now()
    stats = {"synced": 0, "not_found": 0, "errors": 0}
    q, args = ("SELECT * FROM bookings WHERE id=?", (only,)) if only else ("SELECT * FROM bookings WHERE closed=0", ())
    for b in conn.execute(q, args).fetchall():
        if b["scac"] == "VSSL":
            continue                    # vessel-only shipment: nothing to ask the container vendor
        try:
            res = provider.fetch(_reference(conn, b), now)
        except ProviderError as e:
            stats["errors"] += 1
            print("  %s: %s" % (b["booking_no"], e))
            continue
        if not res.found:
            stats["not_found"] += 1
            continue
        stats["synced"] += 1
        _store(conn, b, res, provider, now)
    from .db import fill_event_coords
    fill_event_coords(conn)                                # ports sent without coordinates still go on the map
    conn.commit()
    return stats
