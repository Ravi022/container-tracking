"""Pull shipments that exist in the vendor's portal but not in our database (TimeToCargo only).

Anything you add in the TimeToCargo portal is picked up here: the booking, line, route and container numbers. The list call
is not billed. Runs at the start of every sync cycle, or by hand with `python3 -m tracker portal`.
"""
from __future__ import annotations

from typing import Callable, Dict, List

from .actions import ActionError, add_booking


def import_new(conn, cfg: Dict, provider, log: Callable[[str], None] = print) -> Dict:
    """Add every portal shipment we do not have yet. Returns {"added": [...], "skipped": n}. Providers without a portal list do nothing."""
    if not hasattr(provider, "list_portal"):
        return {"added": [], "skipped": 0}
    from .providers.timetocargo import SCAC_MAP
    back = {v: k for k, v in SCAC_MAP.items() if k != v}           # the vendor's Maersk code MAEI -> our MAEU
    have = {r[0] for r in conn.execute("SELECT booking_no FROM bookings UNION SELECT bl_no FROM bookings WHERE bl_no IS NOT NULL")}
    added: List[str] = []
    skipped = 0
    for it in provider.list_portal():
        if not it["number"] or it["number"] in have:
            continue
        scac = back.get(it["scac"], it["scac"])
        data = {"booking_no": it["number"], "liner": (it["line"] or scac or "").upper(), "scac": scac, "pol": it["pol"], "pod": it["pod"],
                "n_containers": len(it["containers"]) or 1, "container_nos": ",".join(it["containers"]), "flow": "Export"}
        if it["kind"] == "bl":
            data["bl_no"] = it["number"]
        try:
            add_booking(conn, cfg, data)
            added.append(it["number"])
            log("portal: added %s (%s) %s -> %s" % (it["number"], data["liner"], it["pol"], it["pod"]))
        except ActionError as e:
            skipped += 1
            log("portal: skipped %s: %s" % (it["number"], e))
    return {"added": added, "skipped": skipped}
