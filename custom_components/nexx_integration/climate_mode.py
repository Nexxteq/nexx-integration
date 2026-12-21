"""Pure helpers for the NexxClimateSetHvacMode intent (no Home Assistant imports).

Kept apart from intents.py so the mode matching can be tested in a plain venv.
"""

from __future__ import annotations

import re
from typing import Iterable

# Spoken or written words the AI may pass, mapped to HA's hvac_mode values.
# English and Portuguese, because the box's users speak both.
_ALIASES: dict[str, str] = {
    "heat": "heat",
    "heating": "heat",
    "heater": "heat",
    "warm": "heat",
    "aquecer": "heat",
    "aquecimento": "heat",
    "quente": "heat",
    "cool": "cool",
    "cooling": "cool",
    "cold": "cool",
    "ac": "cool",
    "arrefecer": "cool",
    "arrefecimento": "cool",
    "frio": "cool",
    "dry": "dry",
    "dehumidify": "dry",
    "desumidificar": "dry",
    "fan": "fan_only",
    "fan_only": "fan_only",
    "ventilar": "fan_only",
    "ventilacao": "fan_only",
    "ventilação": "fan_only",
    "auto": "auto",
    "automatic": "auto",
    "automatico": "auto",
    "automático": "auto",
    "heat_cool": "heat_cool",
    "off": "off",
    "desligar": "off",
    "desligado": "off",
}


def _normalize(text: str) -> str:
    """'Fan only' / 'heat/cool' / 'heat-cool' -> 'fan_only' / 'heat_cool'."""
    return re.sub(r"[\s/\-]+", "_", text.strip().casefold()).strip("_")


def resolve_hvac_mode(requested: str, available: Iterable[str] | None) -> str | None:
    """Return the entity's hvac mode that matches ``requested``, or None.

    ``available`` is the entity's ``hvac_modes`` attribute. A mode the entity
    does not list is never returned, so the service call can't fail on it.
    """
    modes = [m for m in (available or []) if isinstance(m, str)]
    if not modes or not isinstance(requested, str) or not requested.strip():
        return None
    by_key = {_normalize(m): m for m in modes}
    key = _normalize(requested)
    if key in by_key:
        return by_key[key]
    alias = _ALIASES.get(key)
    if alias is not None and alias in by_key:
        return by_key[alias]
    # "auto" on an entity that only offers heat_cool means the same to a user.
    if alias == "auto" and "heat_cool" in by_key:
        return by_key["heat_cool"]
    return None
