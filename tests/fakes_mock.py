"""Simulated vendor. Lets the whole pipeline (sync, rules, email alerts) run without an API key.

It builds a believable journey from the dates in the booking, and deterministically
(by booking number) injects the problems you see in the real report: slipping ETAs,
rollovers and long waits at a transshipment port.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta

from tracker.providers.base import (ARRIVED_POD, ARRIVED_TS, DEPARTED_POL, DEPARTED_TS, DISCHARGED_POD,
                   DISCHARGED_TS, GATE_IN_POL, LOADED_POL, LOADED_TS, NormalizedEvent,
                   ProviderResult, Reference, ROLLED, TrackingProvider)

HUBS = ["Colombo", "Singapore", "Port Klang"]
PREFIX = {"MAEU": "MSKU", "ONEY": "ONEU", "CMDU": "CMAU", "MSCU": "MSCU", "HLCU": "HLXU",
          "WHLC": "WHLU", "PCIU": "PCIU", "COSU": "CSNU", "EGLV": "EGHU"}


def _h(s: str) -> int:
    return int(hashlib.sha1(s.encode()).hexdigest(), 16)


class MockProvider(TrackingProvider):
    name = "mock"

    def fetch(self, ref: Reference, now: datetime) -> ProviderResult:
        h = _h(ref.booking_no)
        hints = ref.hints
        etd = hints.get("etd_pol")
        eta_plan = hints.get("eta_pod")
        if not etd or not eta_plan:
            return ProviderResult(found=False, message="no schedule to simulate")
        transit = max(2, (eta_plan - etd).days)

        # problems injected from the hash, so each booking behaves the same on every run
        drift = [0, 0, 0, 1, 2, 4, 7, 11][h % 8]            # days the ETA has slipped
        rolled = (h >> 3) % 9 == 0 and etd > now - timedelta(days=12)
        slow_hub = (h >> 5) % 6 == 0
        hub_dwell = 6.5 if slow_hub else 1.5
        if rolled:
            etd = etd + timedelta(days=6)
        eta = eta_plan + timedelta(days=drift + (6 if rolled else 0) + (hub_dwell - 1.5 if slow_hub else 0))

        has_hub = transit >= 10
        hub = HUBS[(h >> 7) % len(HUBS)] if has_hub else ""
        pol = hints.get("pol") or "Kolkata"
        pod = hints.get("pod") or ""
        ev = []

        def add(t, when, loc, planned=None, detail=""):
            ev.append(NormalizedEvent(type=t, ts=when, location=loc,
                                      planned=(when > now) if planned is None else planned, detail=detail))

        if rolled:
            add(ROLLED, etd - timedelta(days=5), pol, False, "Not loaded: vessel full, moved to next sailing")
        add(GATE_IN_POL, etd - timedelta(days=3), pol)
        add(LOADED_POL, etd - timedelta(hours=14), pol)
        add(DEPARTED_POL, etd, pol)
        if has_hub:
            hub_arr = etd + timedelta(days=transit * 0.45)
            add(ARRIVED_TS, hub_arr, hub)
            add(DISCHARGED_TS, hub_arr + timedelta(hours=10), hub)
            add(LOADED_TS, hub_arr + timedelta(days=hub_dwell - 0.3), hub)
            add(DEPARTED_TS, hub_arr + timedelta(days=hub_dwell), hub)
        add(ARRIVED_POD, eta, pod)
        add(DISCHARGED_POD, eta + timedelta(hours=14), pod)

        prefix = PREFIX.get(ref.scac or "", "TRKU")
        n = int(hints.get("n_containers") or 1)
        boxes = ref.container_nos or ["%s%07d" % (prefix, (h + i * 7919) % 10_000_000) for i in range(n)]
        # containers are only known to the vendor once the box is gated in at the port
        known = boxes if etd - timedelta(days=3) <= now else []
        vessels = ["Pacific Dawn", "Bengal Star", "Indus Trader", "Orient Meridian", "Lotus Express"]
        return ProviderResult(
            events=ev, eta_pod=eta, etd_pol=etd,
            vessel="%s %d%s" % (vessels[h % 5], 2600 + h % 50, "E"),
            container_nos=known, provider_ref="mock-%s" % ref.booking_no, found=True,
        )


import csv
from datetime import datetime, timedelta


def make_sample(path: str) -> None:
    """TEST FIXTURE ONLY. A sample report shaped like the real one, with dates relative to today so the demo is always fresh."""
    d = lambda n: (datetime.now() + timedelta(days=n)).strftime("%d/%m/%Y")
    cols = ["Country / POD", "Booking No", "No of CNTR", "Liner", "Status", "GATE IN FACTORY", "DISPATCH FROM PLANT",
            "ETD POL", "ETA POD", "Transit Time (Days)", "1st REMARKS", "Buyer", "Latest Delivery Date", "Penalty Per Day", "Free Days"]
    rows = [
        ["ABIDJAN, IVORY COAST", "SAMPLE-1001", 10, "MAERSK", "Mid Sea", d(-40), d(-34), d(-27), d(11), 38, "Sample row", "Buyer A", d(20), 200, 7],
        ["", "SAMPLE-1002", 10, "MAERSK", "Mid Sea", d(-38), d(-33), d(-26), d(12), 38, "", "Buyer A", d(14), 200, 7],
        ["ABIDJAN, IVORY COAST Total", "", 20, "", "", "", "", "", "", "", "", "", "", "", ""],
        ["CASABLANCA, MOROCCO", "SAMPLE-1003", 5, "MAERSK", "Mid Sea", d(-30), d(-25), d(-17), d(20), 37, "", "Buyer B", d(30), 150, 7],
        ["DA NANG, VIETNAM", "SAMPLE-1004", 16, "WAN HAI", "Mid Sea", d(-28), d(-22), d(-15), d(9), 24, "", "Buyer C", d(15), 100, 7],
        ["HAI PHONG, VIETNAM", "SAMPLE-1005", 3, "PIL", "Mid Sea", d(-20), d(-15), d(-9), d(7), 16, "", "Buyer C", d(12), 100, 7],
        ["KUWAIT", "SAMPLE-1006", 4, "ESL", "Mid Sea", d(-24), d(-20), d(-14), d(8), 22, "", "Buyer D", d(20), 0, 7],
        ["LONDON GATEWAY, U.K.", "SAMPLE-1007", 2, "CMA CGM", "At POL", d(-12), d(-8), d(-1), d(33), 34, "", "Buyer E", d(40), 300, 7],
        ["SOUTHAMPTON, U.K.", "SAMPLE-1008", 10, "ONE", "Mid Sea", d(-26), d(-21), d(-13), d(21), 34, "", "Buyer E", d(25), 300, 7],
        ["TORONTO, CANADA", "SAMPLE-1009", 2, "CMA CGM", "By Rail", d(-9), d(-4), d(3), d(40), 37, "", "Buyer F", d(45), 250, 10],
        ["GDANSK, POLAND - Seamless", "SAMPLE-1010", 4, "MAERSK", "Mid Sea", d(-45), d(-38), d(-30), d(6), 36, "", "Buyer G", d(5), 400, 7],
        ["SIHANOUKVILLE, CAMBODIA", "SAMPLE-1011", 6, "COSCO", "Mid Sea", d(-22), d(-18), d(-8), d(10), 18, "", "Buyer H", d(15), 100, 7],
        ["PORT KLANG WESTPORT, MALAYSIA", "SAMPLE-1012", 3, "VASCO MARITIME", "At POL", d(-6), d(-3), d(2), d(12), 10, "", "Buyer I", d(20), 0, 7],
        ["SOUTHAMPTON, U.K.", "SAMPLE-1013", 8, "ONE", "At POL", d(-16), "", d(-6), d(28), 34, "Waiting for plant dispatch", "Buyer E", d(45), 300, 7],
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)

