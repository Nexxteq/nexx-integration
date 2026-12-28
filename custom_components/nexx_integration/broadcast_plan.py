"""Pure planning for broadcast targets (card #87). No Home Assistant imports.

A broadcast target is an entity that carries the broadcast label and can play
sound (media_player or assist_satellite). The label is the allow-list: nothing
else is ever returned.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

SOUND_DOMAINS = ("assist_satellite", "media_player")


def plan_targets(
    label_id: str,
    entities: Iterable[Any],
    device_areas: Mapping[str, str | None],
    area_names: Mapping[str, str],
    friendly_names: Mapping[str, str],
    labelled_devices: frozenset[str] | set[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Labelled sound entities as [{entity_id, name, area, domain}], sorted by entity_id.

    entities: entity-registry entries (entity_id, labels, area_id, device_id, name, original_name).
    An entity counts when it carries the label itself or its device does
    (labelled_devices). One device with both a satellite and a media player
    (a Voice PE) is used once, through its satellite.
    device_areas: device_id -> area_id. area_names: area_id -> name.
    friendly_names: entity_id -> current state's friendly_name.
    """
    picked: list[Any] = []
    for ent in entities:
        domain = ent.entity_id.partition(".")[0]
        if domain not in SOUND_DOMAINS:
            continue
        if label_id in (ent.labels or ()) or (ent.device_id and ent.device_id in labelled_devices):
            picked.append(ent)
    satellite_devices = {
        e.device_id for e in picked
        if e.device_id and e.entity_id.startswith("assist_satellite.")
    }
    out: list[dict[str, Any]] = []
    for ent in picked:
        domain, _, object_id = ent.entity_id.partition(".")
        if domain == "media_player" and ent.device_id in satellite_devices:
            continue
        area_id = ent.area_id or (device_areas.get(ent.device_id) if ent.device_id else None)
        name = (
            ent.name
            or friendly_names.get(ent.entity_id)
            or ent.original_name
            or object_id
        )
        out.append({
            "entity_id": ent.entity_id,
            "name": name,
            "area": area_names.get(area_id) if area_id else None,
            "domain": domain,
        })
    out.sort(key=lambda d: d["entity_id"])
    return out


def format_prompt_line(targets: list[dict[str, Any]]) -> str:
    """One line for the api_prompt, or "" when nothing is labelled."""
    if not targets:
        return ""
    parts = [f"{t['name']} ({t['area']})" if t["area"] else t["name"] for t in targets]
    return "Broadcast devices (broadcast_message only uses these): " + ", ".join(parts)
