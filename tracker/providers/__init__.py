from __future__ import annotations

from typing import Dict

from .base import ProviderError, TrackingProvider


def get_provider(name: str, cfg: Dict) -> TrackingProvider:
    """Pick the vendor adapter by name from config.json."""
    if name == "terminal49":
        from .terminal49 import Terminal49Provider
        return Terminal49Provider(cfg.get("providers", {}).get("terminal49", {}))
    if name == "timetocargo":
        from .timetocargo import TimeToCargoProvider
        return TimeToCargoProvider(cfg.get("providers", {}).get("timetocargo", {}))
    raise ProviderError("Unknown provider '%s'. Add an adapter in tracker/providers/ first." % name)
