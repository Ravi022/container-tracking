"""TimeToCargo adapter (https://timetocargo.com), API v2. A cheaper alternative to Terminal49 for tracking only.

Written from the vendor's public documentation and its demo key (the structure of a real response), then tested against
recorded responses. Check it against your own bookings with the free trial before relying on it:

    python3 -m tracker probe timetocargo --booking 273955088 --scac MAEU

How it works
* One call does everything: GET /v2/tracking?api_key=..&company=<SCAC>&type=<bk|bl|cn>&value=<number>. The answer comes back
  in the same call (no waiting for a request to be processed). The vendor allows 8 calls a minute per key, so calls are spaced.
* Billing is per tracked shipment. A booking or B/L number counts as ONE shipment however many containers it has, while
  container numbers count one each. So we track by B/L when we have it, else by booking number, and by container number only
  when there is nothing else.
* The vendor's carrier codes differ from Terminal49's in one case: Maersk is MAEI (Terminal49 uses MAEU). `SCAC_MAP` translates.
  Override or add lines under "providers" -> "timetocargo" -> "scac_map" in config.json.

What this vendor does NOT give, compared with Terminal49
* No IMO or MMSI for ships, so live ship positions (Zylalabs) need them from elsewhere. Ships already known keep working
  (they are matched by name). For a new ship, add it to "vessel_ids" in config.json: {"SHIP NAME": {"imo": "...", "mmsi": "..."}}.
* No container holds, terminal fees or last free day, and no "original ETA" (only how many days the ETA has shifted).
* Event times come as the local time at the place, without a time zone, and are stored as given.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from typing import Dict, Optional

from .base import (ARRIVED_INLAND, ARRIVED_POD, ARRIVED_TS, DEPARTED_POL, DEPARTED_TS, DISCHARGED_POD, DISCHARGED_TS,
                   EMPTY_IN, EMPTY_OUT, GATE_IN_POL, GATE_OUT_POD, LOADED_POL, LOADED_TS, OTHER, NormalizedEvent,
                   ProviderError, ProviderResult, Reference, TrackingProvider)

# the vendor's status_code -> our event type (the list is in its OpenAPI document)
STATUS_MAP = {
    "CEP": EMPTY_OUT,         # container empty to shipper
    "CGI": GATE_IN_POL,       # gate in (only counted at the loading port, see _type)
    "CLL": LOADED_POL,        # loaded at the first port of loading
    "VDL": DEPARTED_POL,      # vessel departed the first port of loading
    "VAT": ARRIVED_TS,        # vessel arrived at a transshipment port
    "CDT": DISCHARGED_TS,     # discharged at a transshipment port
    "CLT": LOADED_TS,         # loaded at a transshipment port
    "VDT": DEPARTED_TS,       # vessel departed a transshipment port
    "VAD": ARRIVED_POD,       # vessel arrived at the final port of discharge
    "CDD": DISCHARGED_POD,    # discharged at the final port of discharge
    "CGO": GATE_OUT_POD,      # gate out
    "CDC": ARRIVED_INLAND,    # delivered to the consignee
    "CER": EMPTY_IN,          # empty container returned to the depot
}
# CPS (pickup at shipper), TSD (transshipment delay), LTS, BTS, UNK are kept as OTHER events with the vendor's wording.

# our carrier code (Terminal49 style, as stored on the booking) -> the vendor's code
SCAC_MAP = {"MAEU": "MAEI", "MAEI": "MAEI", "SEAU": "SEAU", "ONEY": "ONEY", "PCIU": "PCIU", "ESPU": "ESPU"}

MIN_GAP_SECONDS = 8.0          # the vendor allows 8 calls a minute per key
_last_call = [0.0]


def _dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat(timespec="minutes") if d else None


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


class TimeToCargoProvider(TrackingProvider):
    name = "timetocargo"

    def __init__(self, cfg: Dict):
        env = cfg.get("api_key_env", "TIMETOCARGO_API_KEY")
        key = os.environ.get(env, "")
        if not key:
            raise ProviderError("Set the %s environment variable to your TimeToCargo API key "
                                "(create it in your TimeToCargo account under API for Developers)" % env)
        self.key = key
        self.base = cfg.get("base_url", "https://tracking.timetocargo.com/v2").rstrip("/")
        self.force_update = bool(cfg.get("force_update", False))
        self.scac_map = dict(SCAC_MAP)
        self.scac_map.update({str(k).upper(): str(v).upper() for k, v in (cfg.get("scac_map") or {}).items()})
        self.vessel_ids = {str(k).upper(): v for k, v in (cfg.get("vessel_ids") or {}).items()}

    # ---------- http ----------
    def _call(self, path: str, params: Dict, method: str = "GET", body: Optional[Dict] = None) -> Dict:
        q = dict(params, api_key=self.key)
        url = "%s%s?%s" % (self.base, path, urllib.parse.urlencode(q))
        last: Optional[Exception] = None
        for attempt in range(3):
            wait = MIN_GAP_SECONDS - (time.time() - _last_call[0])
            if wait > 0:
                time.sleep(wait)
            _last_call[0] = time.time()
            try:
                req = urllib.request.Request(url, headers={"Accept": "application/json", **({"Content-Type": "application/json"} if body is not None else {})},
                                             method=method, data=json.dumps(body).encode() if body is not None else None)
                with urllib.request.urlopen(req, timeout=40) as r:
                    return json.loads(r.read().decode() or "{}")
            except urllib.error.HTTPError as e:
                body = e.read()[:300].decode("utf-8", "replace")
                if e.code == 429 or e.code >= 500:
                    try:
                        pause = float(e.headers.get("Retry-After") or 0)
                    except ValueError:
                        pause = 0
                    time.sleep(max(pause, 15.0 * (attempt + 1)))
                    last = ProviderError("HTTP %s from TimeToCargo" % e.code)
                    continue
                raise ProviderError("%s -> HTTP %s: %s" % (path, e.code, body))        # the key is never put in the message
            except urllib.error.URLError as e:
                time.sleep(3 * (attempt + 1))
                last = ProviderError("network error: %s" % getattr(e, "reason", e))
        raise last or ProviderError("TimeToCargo did not answer")

    # ---------- what to ask for ----------
    def _identifier(self, ref: Reference):
        """(type, number). Booking and B/L numbers count as one shipment each; container numbers one per box, so they come last."""
        if ref.bl_no:
            return "bl", ref.bl_no
        if ref.booking_no:
            return "bk", ref.booking_no
        if ref.container_nos:
            return "cn", ref.container_nos[0]
        raise ProviderError("No booking, B/L or container number to track")

    def _company(self, ref: Reference) -> str:
        scac = (ref.scac or "").upper()
        return self.scac_map.get(scac, scac) or "AUTO"

    # ---------- fetch ----------
    def fetch(self, ref: Reference, now: datetime) -> ProviderResult:
        kind, number = self._identifier(ref)
        params = {"company": self._company(ref), "type": kind, "value": number}
        if self.force_update:
            params["force_update"] = "true"
        doc = self._call("/tracking", params)
        return self.parse(doc, now)

    def list_portal(self):
        """Every active shipment in your TimeToCargo account (the list call is not billed). Each item:
        {number, kind, scac, line, pol, pod, n_containers, containers}."""
        out, page = [], 1
        while True:
            doc = self._call("/shipments", {"limit": 100, "page": page, "status": "ACTIVE"})
            blk = (doc.get("data") or {})
            for s in blk.get("data") or []:
                t = s.get("tracked_item") or {}
                d = ((t.get("data") or {}).get("data")) or {}
                r = self.parse({"success": True, "status": "OK", "data": d}, datetime.now()) if d else None
                comp = (d.get("summary") or {}).get("company") or {}
                scacs = comp.get("scacs") or []
                out.append({"id": s.get("id"), "number": s.get("track_number") or t.get("track_number"), "kind": t.get("track_number_type"),
                            "scac": scacs[0] if scacs else None, "line": comp.get("name"),
                            "pol": r.pol if r else None, "pod": r.pod if r else None,
                            "containers": list(r.container_nos) if r else []})
            meta = blk.get("meta") or {}
            if page >= int(meta.get("totalPages") or 1):
                return out
            page += 1

    def parse(self, doc: Dict, now: datetime) -> ProviderResult:
        """Turn the vendor's answer into our result. Kept apart from the network call so it can be tested on recorded answers."""
        data = doc.get("data") or {}
        status = str(doc.get("status") or "")
        if not doc.get("success") or not data or status == "INFO_NOT_FOUND" or (not data.get("containers") and not data.get("summary")):
            return ProviderResult(found=False, message=doc.get("status_description") or status or "The vendor has no data for this number yet")
        loc = {l.get("id"): l for l in data.get("locations") or []}
        summ = data.get("summary") or {}
        pol, pod = summ.get("pol") or {}, summ.get("pod") or {}
        dest = summ.get("destination") or {}
        if dest.get("location") and dest.get("location") != pod.get("location") and self._far(loc.get(dest["location"]), loc.get(pod.get("location"))):
            pod = dest                      # the cargo goes on well beyond the vendor's "pod": use the real destination (its date may be missing)
        meta = data.get("tracking_metadata") or {}
        refs = data.get("references") or {}
        company = summ.get("company") or {}
        scacs = company.get("scacs") or []

        def place(block):
            return loc.get(block.get("location")) or {}

        res = ProviderResult(provider_ref=meta.get("id"), found=True, routing_enabled=False,
                             pol=place(pol).get("name"), pod=place(pod).get("name"),
                             pol_locode=place(pol).get("locode"), pod_locode=place(pod).get("locode"),
                             eta_pod=_dt(pod.get("date")), etd_pol=_dt(pol.get("date")),
                             line_checked_at=_dt(meta.get("updated_at")))
        shift = pod.get("eta_shift_days")
        if res.eta_pod and isinstance(shift, (int, float)):
            res.eta_pod_original = res.eta_pod - timedelta(days=shift)
        res.line = {"scac": scacs[0] if scacs else None, "name": company.get("name"), "tracking_url": company.get("url")}
        res.shipment_info = {"shipping_line_name": company.get("full_name") or company.get("name"),
                             "shipping_line_scac": scacs[0] if scacs else None,
                             "booking_number": ", ".join(refs.get("booking_numbers") or []) or None,
                             "bill_of_lading_number": ", ".join(refs.get("bill_of_lading_numbers") or []) or None,
                             "shipment_status": data.get("shipment_status"), "vendor": "timetocargo"}
        for l in loc.values():
            code, lat, lon = l.get("locode"), _num(l.get("lat")), _num(l.get("lng"))
            if code and lat is not None and lon is not None:
                res.ports[code] = {"name": l.get("name"), "country": l.get("country_iso_code") or l.get("country"),
                                   "lat": lat, "lon": lon, "tz": None}
        pol_id, pod_id = pol.get("location"), pod.get("location")
        for c in data.get("containers") or []:
            cno = c.get("number") or ""
            if cno:
                res.container_nos.append(cno)
                res.container_info[cno] = {"size": c.get("type"), "ctype": c.get("iso_code"), "status": data.get("shipment_status"),
                                           "holds": [], "fees": []}
            for e in c.get("events") or []:
                ts = _dt(e.get("date"))
                if not ts:
                    continue
                p = loc.get(e.get("location")) or {}
                res.events.append(NormalizedEvent(
                    type=self._type(e.get("status_code"), e.get("location"), pol_id, pod_id, e.get("status")), ts=ts, location=p.get("name") or "",
                    container_no=cno, planned=not e.get("actual"), detail=e.get("status") or "",
                    vessel=e.get("vessel") or "", voyage=e.get("voyage") or "", locode=p.get("locode") or "",
                    lat=_num(p.get("lat")), lon=_num(p.get("lng")), raw_name=e.get("status") or "", data_source="timetocargo"))
        cur = self._current_vessel(res.events)
        if cur:
            res.vessel, res.voyage = cur[0], cur[1]
            ids = self.vessel_ids.get(cur[0].upper())
            if ids and ids.get("imo"):
                res.vessel_imo = str(ids["imo"])
        else:                                    # nothing has sailed yet: the planned vessel, if the vendor names one
            planned = sorted((e for e in res.events if e.vessel), key=lambda e: e.ts)
            if planned:
                res.vessel, res.voyage = planned[0].vessel, planned[0].voyage
                ids = self.vessel_ids.get(res.vessel.upper())
                if ids and ids.get("imo"):
                    res.vessel_imo = str(ids["imo"])
        for name, ids in self.vessel_ids.items():
            if ids.get("imo") and ids.get("mmsi") and any((e.vessel or "").upper() == name for e in res.events):
                res.vessels.append({"imo": str(ids["imo"]), "name": name, "mmsi": str(ids["mmsi"])})
        return res

    @staticmethod
    def _far(a, b, nm: float = 150.0) -> bool:
        """True when two vendor locations are clearly different places (nearby ports of one city do not count)."""
        from ..geo import haversine_nm
        try:
            return haversine_nm((float(a["lat"]), float(a["lng"])), (float(b["lat"]), float(b["lng"]))) > nm
        except (TypeError, ValueError, KeyError):
            return False

    @staticmethod
    def _type(code, location_id, pol_id, pod_id=None, text=None) -> str:
        t = STATUS_MAP.get((code or "").upper(), OTHER)
        low = (text or "").lower()
        if t == OTHER and "arrival at t/s" in low:
            t = ARRIVED_TS
        elif t == OTHER and "gate in to outbound" in low and location_id == pol_id:
            t = GATE_IN_POL
        elif t == OTHER and "gate out from inbound" in low and location_id == pod_id:
            t = GATE_OUT_POD
        if t == GATE_IN_POL and location_id != pol_id:       # a gate-in anywhere but the loading port is not "at POL"
            return OTHER
        return t

    @staticmethod
    def _current_vessel(events):
        """(vessel, voyage) of the latest event that has already happened and names a vessel."""
        done = sorted((e for e in events if not e.planned and e.vessel), key=lambda e: e.ts)
        return (done[-1].vessel, done[-1].voyage) if done else None

    def remove_from_portal(self, number: str) -> str:
        """Delete the shipment with this tracking number from your TimeToCargo account, so it stops counting against the plan.
        Finds the portal's own id from the active list first; refuses if the number is not in the list (nothing is guessed)."""
        want = (number or "").strip().upper()
        ids = [s["id"] for s in self.list_portal() if s.get("id") and (s.get("number") or "").strip().upper() == want]
        if not ids:
            raise ProviderError("%s is not in the TimeToCargo active list (already removed?)" % number)
        self._call("/shipments", {}, method="DELETE", body={"shipmentIds": ids})
        return "removed %d shipment%s from TimeToCargo" % (len(ids), "" if len(ids) == 1 else "s")

    def stop_tracking(self, provider_ref: str) -> str:
        raise ProviderError("Use remove_from_portal(booking number) for TimeToCargo")

    def resume_tracking(self, provider_ref: str) -> str:
        return "will be registered again at the next refresh"
