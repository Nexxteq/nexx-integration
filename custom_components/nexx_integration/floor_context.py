"""Floor/area context injection for the Assist api_prompt.

Reads Home Assistant's floor + area registries and appends a floor->area map
to the api_prompt sent to the conversation add-on, so the agent knows which
areas belong to which floor. Pure rendering lives in floor_plan.py.
"""
from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, floor_registry as fr

from .broadcast import broadcast_prompt_line
from .floor_plan import format_floor_map
from .prompt_compact import compact_api_prompt

_LOGGER = logging.getLogger(__name__)


def build_floor_map_block(hass: HomeAssistant) -> str:
    """Build the floor->area map text block from the registries.

    Floor-centric: if no floors are defined, returns "" (the entity list
    already carries area info). Fail-soft: any error returns "".
    """
    try:
        floor_reg = fr.async_get(hass)
        area_reg = ar.async_get(hass)

        floors = list(floor_reg.async_list_floors())
        if not floors:
            return ""

        areas = list(area_reg.async_list_areas())

        # Group area names by floor_id.
        by_floor: dict[str, list[str]] = {}
        unassigned: list[str] = []
        valid_floor_ids = {f.floor_id for f in floors}
        for area in areas:
            floor_id = area.floor_id
            if floor_id and floor_id in valid_floor_ids:
                by_floor.setdefault(floor_id, []).append(area.name)
            else:
                unassigned.append(area.name)

        # Order floors by level (None last), then name; sort areas by name.
        def _floor_sort_key(f):
            return (f.level is None, f.level if f.level is not None else 0, f.name)

        ordered_floors: list[tuple[str, list[str]]] = [
            (f.name, sorted(by_floor.get(f.floor_id, [])))
            for f in sorted(floors, key=_floor_sort_key)
        ]

        return format_floor_map(ordered_floors, sorted(unassigned))
    except Exception as err:  # noqa: BLE001 - fail-soft, never break the turn
        _LOGGER.warning("Failed to build floor map block: %s", err)
        return ""


def enrich_api_prompt(hass: HomeAssistant, base_prompt: str) -> str:
    """Return base_prompt made compact (prompt_compact.py), with the floor map
    and the broadcast-devices line (card #87) appended."""
    base_prompt = compact_api_prompt(base_prompt)
    blocks = [b for b in (base_prompt, build_floor_map_block(hass), broadcast_prompt_line(hass)) if b]
    return "\n\n".join(blocks)
