"""Terminal49 adapter (https://terminal49.com). Checked against one real Maersk booking on a trial account.

Pulls everything the vendor exposes: shipment, every container (type, size, holds, fees, last free day),
every event with vessel, voyage and port coordinates, and the vendor route/vessel position when the
account has the routing feature. Field names are read defensively (.get), so a missing field gives an
empty value, not a crash.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Dict, Optional

from .base import (ARRIVED_INLAND, ARRIVED_POD, ARRIVED_TS, DEPARTED_POL, DEPARTED_TS, DISCHARGED_POD,
                   DISCHARGED_TS, EMPTY_IN, EMPTY_OUT, GATE_IN_POL, GATE_OUT_POD, LOADED_POL, LOADED_TS, OTHER,
                   RAIL_ARRIVED, RAIL_DEPARTED, RAIL_LOADED, RAIL_UNLOADED, VESSEL_BERTHED,
                   NormalizedEvent, ProviderError, ProviderResult, Reference, TrackingProvider)

# vendor event name -> our event type (verify against the vendor's current event list)
EVENT_MAP = {
    "container.transport.full_in": GATE_IN_POL,
    "container.transport.vessel_loaded": LOADED_POL,
    "container.transport.vessel_departed": DEPARTED_POL,
    "container.transport.transshipment_arrived": ARRIVED_TS,
    "container.transport.transshipment_discharged": DISCHARGED_TS,
    "container.transport.transshipment_loaded": LOADED_TS,
    "container.transport.transshipment_departed": DEPARTED_TS,
    "container.transport.vessel_arrived": ARRIVED_POD,
    "container.transport.vessel_discharged": DISCHARGED_POD,
    "container.transport.full_out": GATE_OUT_POD,
    "container.transport.empty_out": EMPTY_OUT,
    "container.transport.empty_in": EMPTY_IN,
    "container.transport.vessel_berthed": VESSEL_BERTHED,
    "container.transport.rail_loaded": RAIL_LOADED,
    "container.transport.rail_departed": RAIL_DEPARTED,
    "container.transport.rail_arrived": RAIL_ARRIVED,
    "container.transport.rail_unloaded": RAIL_UNLOADED,
    "container.transport.arrived_at_inland_destination": ARRIVED_INLAND,
}


def iso_dt(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat(timespec="minutes") if d else None


def _dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d.astimezone().replace(tzinfo=None)   # vendor sends UTC; store local time
    except ValueError:
        return None


class Terminal49Provider(TrackingProvider):
    name = "terminal49"

    def __init__(self, cfg: Dict):
        key = os.environ.get(cfg.get("api_key_env", "TERMINAL49_API_KEY"), "")
        if not key:
            raise ProviderError("Set the %s environment variable to your Terminal49 API key"
                                % cfg.get("api_key_env", "TERMINAL49_API_KEY"))
        self.key = key
        self._terminals = {}     # port id -> terminals, so each port is asked about once per run
        self.routing = None      # None = not tried yet, True/False = account has the routing feature or not
        self.base = cfg.get("base_url", "https://api.terminal49.com/v2").rstrip("/")

    def _call(self, method: str, path: str, body: Optional[dict] = None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={
            "Authorization": "Token " + self.key,
            "Content-Type": "application/vnd.api+json",
            "Accept": "application/json",
        })
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                if e.code == 429 or e.code >= 500:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ProviderError("%s %s -> HTTP %s: %s" % (method, path, e.code, e.read()[:300]))
            except urllib.error.URLError as e:
                time.sleep(2 * (attempt + 1))
                last = e
        raise ProviderError("network error: %s" % last)

    def _register(self, ref: Reference):
        """Ask the vendor to start tracking. Returns the tracking request id, or None if it already exists."""
        kind, number = ref.kind_and_number
        if not ref.scac:
            raise ProviderError("shipping line code (SCAC) missing for %s" % ref.booking_no)
        try:
            doc = self._call("POST", "/tracking_requests", {"data": {"type": "tracking_request", "attributes": {
                "request_type": kind, "request_number": number, "scac": ref.scac}}})
        except ProviderError as e:
            if "HTTP 422" in str(e):          # already registered earlier
                return None
            raise
        return doc.get("data", {}).get("id")

    def _wait_for_shipment(self, request_id: str, tries: int = 6, pause: float = 5.0):
        """The vendor looks the number up at the shipping line in the background.
        Returns (shipment_id, message). shipment_id is None while pending or if it failed."""
        status, reason = "pending", ""
        for i in range(tries):
            doc = self._call("GET", "/tracking_requests/%s" % request_id)
            d = doc.get("data", {})
            a = d.get("attributes", {})
            status, reason = a.get("status", "pending"), a.get("failed_reason") or ""
            rel = (d.get("relationships", {}).get("tracked_object", {}) or {}).get("data") or {}
            if rel.get("id"):
                return rel["id"], "tracking started"
            if status == "failed":
                return None, "vendor could not track it: %s" % (reason or "no reason given")
            time.sleep(pause)
        return None, "vendor is still looking it up (status: %s). Try again in a few minutes." % status

    def _routing(self, container_id: str):
        """Vendor-drawn route and live vessel position. Needs the 'routing' feature on the account.
        Returns the GeoJSON, or None. A 403 means the feature is off; we remember that and stop asking."""
        if self.routing is False:
            return None
        try:
            doc = self._call("GET", "/containers/%s/map_geojson" % container_id)
        except ProviderError as e:
            if "HTTP 403" in str(e):
                self.routing = False
                return None
            raise
        self.routing = True
        return doc

    @staticmethod
    def _num(v):
        try:
            return float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def fetch(self, ref: Reference, now: datetime) -> ProviderResult:
        kind, number = ref.kind_and_number
        shipment_id = ref.provider_ref
        if not shipment_id:
            request_id = self._register(ref)
            if request_id:
                shipment_id, msg = self._wait_for_shipment(request_id)
                if not shipment_id:
                    return ProviderResult(found=False, message=msg)
            else:
                listing = self._call("GET", "/shipments?q=%s" % number)
                rows = listing.get("data", [])
                if not rows:
                    return ProviderResult(found=False, message="already registered earlier; vendor has no shipment yet")
                shipment_id = rows[0]["id"]
        doc = self._call("GET", "/shipments/%s?include=containers,port_of_lading,port_of_discharge,pod_terminal,destination" % shipment_id)
        a = doc.get("data", {}).get("attributes", {})
        res = ProviderResult(provider_ref=shipment_id, voyage=a.get("pod_voyage_number"),
                             vessel=a.get("pod_vessel_name"), vessel_imo=a.get("pod_vessel_imo"),
                             pol=a.get("port_of_lading_name"), pod=a.get("port_of_discharge_name"),
                             pol_locode=a.get("port_of_lading_locode"), pod_locode=a.get("port_of_discharge_locode"),
                             eta_pod=_dt(a.get("pod_ata_at")) or _dt(a.get("pod_eta_at")),
                             etd_pol=_dt(a.get("pol_atd_at")) or _dt(a.get("pol_etd_at")),
                             eta_pod_original=_dt(a.get("pod_original_eta_at")),
                             etd_pol_original=_dt(a.get("pol_original_etd_at")),
                             line_checked_at=_dt(a.get("line_tracking_last_succeeded_at")),
                             tracking_stopped=a.get("line_tracking_stopped_reason"),
                             shipment_info={k: a.get(k) for k in (
                                 "shipping_line_name", "shipping_line_scac", "bill_of_lading_number", "booking_number",
                                 "ref_numbers", "customer_name", "destination_name", "destination_eta_at",
                                 "pod_timezone", "pol_timezone", "line_tracking_last_attempted_at")})
        self._collect_ports(doc.get("included", []), res)
        line_id = (((doc.get("data", {}).get("relationships") or {}).get("shipping_line") or {}).get("data") or {}).get("id")
        res.line = self._line(line_id)
        res.tracking_request = self._tracking_request(shipment_id)
        for inc in doc.get("included", []):
            if inc.get("type") != "container":
                continue
            ca = inc.get("attributes", {})
            cno = ca.get("number", "")
            res.container_nos.append(cno)
            length = ca.get("equipment_length")
            size = "%s%s" % (length or "", "HC" if ca.get("equipment_height") == "high_cube" else "")
            lbs = self._num(ca.get("weight_in_lbs"))
            res.container_info[cno] = {
                "size": size, "ctype": ca.get("equipment_type"), "status": ca.get("current_status"),
                "available": ca.get("available_for_pickup"),
                "holds": [h.get("name") or h.get("status") for h in ca.get("holds_at_pod_terminal") or [] if isinstance(h, dict)],
                "fees": [{"type": f.get("type"), "amount": f.get("amount")} for f in ca.get("fees_at_pod_terminal") or [] if isinstance(f, dict)],
                "last_free_day": ca.get("pickup_lfd") or ca.get("ssl_lfd"),
                "seal": ca.get("seal_number"), "weight_kg": round(lbs * 0.45359237, 1) if lbs else None,
                "pod_arrived_at": iso_dt(_dt(ca.get("pod_arrived_at"))), "pod_discharged_at": iso_dt(_dt(ca.get("pod_discharged_at"))),
                "full_out_at": iso_dt(_dt(ca.get("pod_full_out_at") or ca.get("final_destination_full_out_at"))),
                "terminal_location": ca.get("location_at_pod_terminal"),
                "raw": ca}
            ev = self._call("GET", "/containers/%s/transport_events?include=location,vessel,terminal" % inc["id"])
            raw = {r["id"]: r.get("attributes", {}) for r in self._call("GET", "/containers/%s/raw_events" % inc["id"]).get("data", [])}
            self._collect_ports(ev.get("included", []), res)
            vessels = {i["id"]: i.get("attributes", {}) for i in ev.get("included", []) if i.get("type") == "vessel"}
            for v in vessels.values():
                if v.get("imo"):
                    res.vessels.append({"imo": str(v["imo"]), "name": v.get("name"), "mmsi": v.get("mmsi"),
                                        "lat": self._num(v.get("latitude")), "lon": self._num(v.get("longitude")),
                                        "speed_knots": self._num(v.get("nautical_speed_knots")),
                                        "heading": self._num(v.get("navigational_heading_degrees")),
                                        "position_ts": iso_dt(_dt(v.get("position_timestamp")))})
            places = {i["id"]: i.get("attributes", {}) for i in ev.get("included", []) if i.get("type") in ("port", "metro_area", "rail_terminal")}
            for e in ev.get("data", []):
                ea = e.get("attributes", {})
                ts = _dt(ea.get("timestamp"))
                if not ts or ea.get("invalidated_at"):
                    continue
                rel = e.get("relationships", {})
                pa = places.get(((rel.get("location") or {}).get("data") or {}).get("id"), {})
                va = vessels.get(((rel.get("vessel") or {}).get("data") or {}).get("id"), {})
                name = ea.get("event", "")
                est = ".estimated." in name                       # vendor marks forecasts as "estimated.*"
                res.events.append(NormalizedEvent(
                    type=EVENT_MAP.get(name.replace(".estimated.", "."), OTHER), ts=ts,
                    location=pa.get("name") or ea.get("location_name") or ea.get("location_locode") or "",
                    container_no=cno, planned=est or ts > now, detail=name,
                    vessel=va.get("name") or ea.get("vessel_name") or "", voyage=ea.get("voyage_number") or "",
                    locode=ea.get("location_locode") or pa.get("code") or "",
                    lat=self._num(pa.get("latitude")), lon=self._num(pa.get("longitude")),
                    raw_name=(raw.get(((rel.get("source_event") or {}).get("data") or {}).get("id"), {}).get("original_event")) or "",
                    data_source=ea.get("data_source") or "", tz=ea.get("timezone") or pa.get("time_zone") or "",
                    ts_utc=ea.get("timestamp") or ""))
            gj = self._routing(inc["id"])
            if gj:
                res.geojson[cno] = gj
        res.routing_enabled = self.routing
        for code, port in res.ports.items():
            if port.get("id"):
                res.terminals[code] = self._port_terminals(port["id"])
        res.shipment_info["pod_voyage"] = res.voyage
        res.shipment_info["pod_vessel"] = res.vessel
        cur = self._current_vessel(res.events)      # the ship the cargo is on right now, not the one planned for the last leg
        if cur:
            res.vessel, res.voyage = cur[0], cur[1] or res.voyage
            res.vessel_imo = next((v["imo"] for v in res.vessels if (v.get("name") or "") == cur[0]), res.vessel_imo)
        return res

    def _line(self, line_id):
        """The shipping line's own page: where to track it on their site, and which fields they actually supply."""
        if not line_id:
            return {}
        try:
            a = self._call("GET", "/shipping_lines/%s" % line_id).get("data", {}).get("attributes", {})
        except ProviderError:
            return {}
        provided = a.get("provided_data") or {}
        return {"scac": a.get("scac"), "name": a.get("name"), "tracking_url": a.get("tracking_url"),
                "provides": sorted(k for k, v in provided.items() if v is True and not k.endswith("_notes")),
                "does_not_provide": sorted(k for k, v in provided.items() if v is False),
                "notes": {k[:-6]: v for k, v in provided.items() if k.endswith("_notes") and v}}

    def _tracking_request(self, shipment_id):
        """How the vendor's registration of this booking is doing (created, pending, failed, retrying)."""
        try:
            rows = self._call("GET", "/tracking_requests?page[size]=100").get("data", [])
        except ProviderError:
            return {}
        for r in rows:
            tgt = ((r.get("relationships", {}).get("tracked_object") or {}).get("data") or {}).get("id")
            if tgt == shipment_id:
                a = r.get("attributes", {})
                return {"vendor_id": r.get("id"), "status": a.get("status"), "failed_reason": a.get("failed_reason_message") or a.get("failed_reason"),
                        "is_retrying": bool(a.get("is_retrying")), "retry_count": a.get("retry_count"),
                        "created_at": a.get("created_at"), "updated_at": a.get("updated_at")}
        return {}

    def _port_terminals(self, port_id):
        if port_id not in self._terminals:
            try:
                doc = self._call("GET", "/ports/%s?include=terminals" % port_id)
            except ProviderError:
                doc = {}
            self._terminals[port_id] = [
                {"name": t["attributes"].get("name"), "nickname": t["attributes"].get("nickname"),
                 "code": t["attributes"].get("smdg_code") or t["attributes"].get("firms_code")}
                for t in doc.get("included", []) if t.get("type") == "terminal"]
        return self._terminals[port_id]

    # ---- vendor actions the CLI can trigger ----
    def stop_tracking(self, provider_ref: str) -> str:
        self._call("PATCH", "/shipments/%s/stop_tracking" % provider_ref)
        return "tracking stopped"

    def resume_tracking(self, provider_ref: str) -> str:
        self._call("PATCH", "/shipments/%s/resume_tracking" % provider_ref)
        return "tracking resumed"

    def list_webhooks(self):
        return [{"id": w["id"], "url": w["attributes"].get("url"), "active": w["attributes"].get("active"),
                 "events": w["attributes"].get("events")} for w in self._call("GET", "/webhooks").get("data", [])]

    def register_webhook(self, url: str, events=None):
        """Ask the vendor to call this URL when something changes. Returns (id, secret). The secret is shown once."""
        events = events or ["container.transport.vessel_loaded", "container.transport.vessel_departed",
                            "container.transport.vessel_arrived", "container.transport.vessel_discharged",
                            "container.transport.transshipment_arrived", "container.transport.transshipment_discharged",
                            "container.transport.transshipment_loaded", "container.transport.transshipment_departed",
                            "container.transport.full_out", "container.transport.rail_departed",
                            "shipment.estimated.arrival",
                            "tracking_request.succeeded", "tracking_request.failed"]
        doc = self._call("POST", "/webhooks", {"data": {"type": "webhook", "attributes": {"url": url, "active": True, "events": events}}})
        d = doc.get("data", {})
        return d.get("id"), (d.get("attributes", {}) or {}).get("secret")

    def delete_webhook(self, webhook_id: str):
        self._call("DELETE", "/webhooks/%s" % webhook_id)

    @staticmethod
    def _current_vessel(events):
        """(vessel, voyage) of the latest event that has already happened and names a vessel."""
        done = sorted((e for e in events if not e.planned and e.vessel), key=lambda e: e.ts)
        return (done[-1].vessel, done[-1].voyage) if done else None

    def _collect_ports(self, included, res):
        for i in included:
            if i.get("type") in ("port", "metro_area", "rail_terminal"):
                at = i.get("attributes", {})
                code = at.get("code") or at.get("locode")
                if code and (at.get("latitude") is not None):
                    res.ports[code] = {"id": i.get("id"), "name": at.get("name"), "country": at.get("country_code"),
                                       "lat": self._num(at.get("latitude")), "lon": self._num(at.get("longitude")),
                                       "tz": at.get("time_zone")}
