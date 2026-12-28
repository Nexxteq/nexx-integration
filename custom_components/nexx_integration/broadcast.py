"""Broadcast targets for the add-on (card #87): HA side.

Raw data only (the add-on owns target resolution and playback):
- ensure the `nexxteq-broadcast` label exists (so installers just pick it);
- `_broadcast_targets` primitive: labelled sound entities + the house voice
  (preferred Assist pipeline's TTS engine, language, voice);
- one api_prompt line listing them, so the AI knows the targets up front.
Pure planning lives in broadcast_plan.py.
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.const import ATTR_FRIENDLY_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
    label_registry as lr,
)

from .broadcast_plan import format_prompt_line, plan_targets
from .const import BROADCAST_LABEL_ID, BROADCAST_LABEL_NAME

_LOGGER = logging.getLogger(__name__)


@callback
def async_ensure_broadcast_label(hass: HomeAssistant) -> None:
    """Create the broadcast label if it does not exist. Never raises."""
    try:
        reg = lr.async_get(hass)
        if reg.async_get_label(BROADCAST_LABEL_ID) or reg.async_get_label_by_name(
            BROADCAST_LABEL_NAME
        ):
            return
        reg.async_create(
            BROADCAST_LABEL_NAME,
            icon="mdi:bullhorn",
            description="Nexxteq: the assistant may broadcast messages to this device",
        )
        _LOGGER.info("Created label %s", BROADCAST_LABEL_NAME)
    except Exception:  # noqa: BLE001 - must never break setup
        _LOGGER.exception("Could not create label %s", BROADCAST_LABEL_NAME)


def _label_id(hass: HomeAssistant) -> str | None:
    reg = lr.async_get(hass)
    label = reg.async_get_label(BROADCAST_LABEL_ID) or reg.async_get_label_by_name(
        BROADCAST_LABEL_NAME
    )
    return label.label_id if label else None


@callback
def collect_broadcast_targets(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Labelled sound entities with name, area, domain and current state."""
    label_id = _label_id(hass)
    if label_id is None:
        return []
    ent_reg = er.async_get(hass)
    entities = er.async_entries_for_label(ent_reg, label_id)
    dev_reg = dr.async_get(hass)
    device_areas = {
        e.device_id: getattr(dev_reg.async_get(e.device_id), "area_id", None)
        for e in entities
        if e.device_id
    }
    area_names = {a.id: a.name for a in ar.async_get(hass).async_list_areas()}
    friendly: dict[str, str] = {}
    states: dict[str, str] = {}
    for e in entities:
        st = hass.states.get(e.entity_id)
        if st is not None:
            states[e.entity_id] = st.state
            if name := st.attributes.get(ATTR_FRIENDLY_NAME):
                friendly[e.entity_id] = name
    targets = plan_targets(label_id, entities, device_areas, area_names, friendly)
    for t in targets:
        t["state"] = states.get(t["entity_id"], "unavailable")
    return targets


@callback
def house_voice(hass: HomeAssistant) -> dict[str, Any]:
    """The preferred Assist pipeline's TTS engine/language/voice (None when unknown)."""
    voice: dict[str, Any] = {"tts_engine": None, "tts_language": None, "tts_voice": None}
    try:
        from homeassistant.components.assist_pipeline import async_get_pipeline

        pipeline = async_get_pipeline(hass)
        voice.update(
            tts_engine=pipeline.tts_engine,
            tts_language=pipeline.tts_language,
            tts_voice=pipeline.tts_voice,
        )
    except Exception as err:  # noqa: BLE001 - assist_pipeline not loaded / no pipeline
        _LOGGER.debug("No preferred pipeline for broadcast voice: %s", err)
    return voice


async def broadcast_targets(
    hass: HomeAssistant, args: dict[str, Any], ha_token: str | None = None
) -> dict[str, Any]:
    """Primitive `_broadcast_targets` (standard {success, data} shape)."""
    targets = collect_broadcast_targets(hass)
    return {"success": True, "data": {"devices": targets, **house_voice(hass)}}


def broadcast_prompt_line(hass: HomeAssistant) -> str:
    """api_prompt line, "" when nothing is labelled or on any error."""
    try:
        return format_prompt_line(collect_broadcast_targets(hass))
    except Exception as err:  # noqa: BLE001 - never break the turn
        _LOGGER.warning("Broadcast prompt line failed: %s", err)
        return ""
