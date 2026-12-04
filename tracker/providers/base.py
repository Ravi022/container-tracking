"""The contract every tracking vendor adapter must follow.

Adding a new aggregator = one new file that implements TrackingProvider.
Nothing else in the system knows which vendor is in use.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

# Normalised event types. Vendors use their own names; adapters translate to these.
PLANT_GATE_IN = "PLANT_GATE_IN"
PLANT_DISPATCH = "PLANT_DISPATCH"
RAIL_DEPARTED = "RAIL_DEPARTED"
GATE_IN_POL = "GATE_IN_POL"
LOADED_POL = "LOADED_POL"
DEPARTED_POL = "DEPARTED_POL"
ARRIVED_TS = "ARRIVED_TS"          # transshipment hub
DISCHARGED_TS = "DISCHARGED_TS"
LOADED_TS = "LOADED_TS"
DEPARTED_TS = "DEPARTED_TS"
ARRIVED_POD = "ARRIVED_POD"
DISCHARGED_POD = "DISCHARGED_POD"
GATE_OUT_POD = "GATE_OUT_POD"
ROLLED = "ROLLED"                  # carrier moved the container to a later vessel
EMPTY_OUT = "EMPTY_OUT"            # empty box collected for stuffing
EMPTY_IN = "EMPTY_IN"              # empty box returned to the line
VESSEL_BERTHED = "VESSEL_BERTHED"
RAIL_LOADED = "RAIL_LOADED"
RAIL_ARRIVED = "RAIL_ARRIVED"
RAIL_UNLOADED = "RAIL_UNLOADED"
ARRIVED_INLAND = "ARRIVED_INLAND"  # reached the inland destination after the port
OTHER = "OTHER"

STATE_BY_EVENT = {
    PLANT_GATE_IN: "At plant",
    PLANT_DISPATCH: "Plant to port",
    RAIL_DEPARTED: "By Rail",
    GATE_IN_POL: "At POL",
    LOADED_POL: "At POL",
    ROLLED: "At POL",
    DEPARTED_POL: "Mid Sea",
    ARRIVED_TS: "Transshipment",
    DISCHARGED_TS: "Transshipment",
    LOADED_TS: "Transshipment",
    DEPARTED_TS: "Mid Sea",
    ARRIVED_POD: "At POD",
    DISCHARGED_POD: "At POD",
    GATE_OUT_POD: "Delivered",
}


@dataclass
class Reference:
    """What we know about a shipment, used to ask the vendor about it."""
    booking_id: int
    booking_no: str
    bl_no: Optional[str]
    scac: Optional[str]
    container_nos: List[str] = field(default_factory=list)
    provider_ref: Optional[str] = None
    # extra context the mock provider uses; real vendors ignore it
    hints: Dict = field(default_factory=dict)

    @property
    def kind_and_number(self):
        """Best identifier available. B/L is the most reliable, booking the least."""
        if self.bl_no:
            return "bill_of_lading", self.bl_no
        if self.container_nos:
            return "container", self.container_nos[0]
        return "booking_number", self.booking_no


@dataclass
class NormalizedEvent:
    type: str
    ts: datetime
    location: str = ""
    container_no: str = ""
    planned: bool = False      # True = estimate for the future, False = it happened
    detail: str = ""
    vessel: str = ""
    voyage: str = ""
    locode: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    raw_name: str = ""         # the shipping line's own wording, e.g. "GATE-OUT"
    data_source: str = ""      # who reported it: shipping_line, terminal, ...
    tz: str = ""               # time zone of the place, so the time can be shown as local time there
    ts_utc: str = ""


@dataclass
class ProviderResult:
    events: List[NormalizedEvent] = field(default_factory=list)
    eta_pod: Optional[datetime] = None
    etd_pol: Optional[datetime] = None
    vessel: Optional[str] = None
    voyage: Optional[str] = None
    pol: Optional[str] = None            # port names as the vendor reports them
    pod: Optional[str] = None
    eta_pod_original: Optional[datetime] = None
    etd_pol_original: Optional[datetime] = None
    container_info: Dict[str, Dict] = field(default_factory=dict)   # number -> {size, status, holds, last_free_day}
    container_nos: List[str] = field(default_factory=list)
    provider_ref: Optional[str] = None
    found: bool = True          # False = vendor does not know this reference (yet)
    message: str = ""
    # everything else the vendor knows, kept for the map and the container detail screens
    ports: Dict[str, Dict] = field(default_factory=dict)       # locode -> {name, lat, lon, country, tz}
    vessels: List[Dict] = field(default_factory=list)          # {imo, name, mmsi, lat, lon, speed_knots, heading, position_ts}
    shipment_info: Dict = field(default_factory=dict)
    geojson: Dict[str, Dict] = field(default_factory=dict)     # container no -> vendor route (only if the account has routing)
    routing_enabled: Optional[bool] = None
    pol_locode: Optional[str] = None
    pod_locode: Optional[str] = None
    vessel_imo: Optional[str] = None
    line_checked_at: Optional[datetime] = None
    tracking_stopped: Optional[str] = None
    line: Dict = field(default_factory=dict)             # shipping line: name, tracking_url, provided_data
    tracking_request: Dict = field(default_factory=dict)  # status, failed_reason, retry state
    terminals: Dict[str, List[Dict]] = field(default_factory=dict)   # port locode -> terminals


class ProviderError(Exception):
    pass


class TrackingProvider:
    name = "base"

    # Optional vendor actions. Adapters that support them override these.
    def stop_tracking(self, provider_ref: str) -> str:  # pragma: no cover
        raise NotImplementedError

    def resume_tracking(self, provider_ref: str) -> str:  # pragma: no cover
        raise NotImplementedError

    def fetch(self, ref: Reference, now: datetime) -> ProviderResult:  # pragma: no cover
        """Return the latest known state. Create the tracking request first if needed."""
        raise NotImplementedError
