"""Broadcast targets for the add-on (card #87): HA side.

Raw data only (the add-on owns target resolution and playback):
- ensure the `nexxteq-broadcast` label exists (so installers just pick it);
- `_broadcast_targets` primitive: labelled sound entities + the house voice
  (preferred Assist pipeline's TTS engine, language, voice);
- one api_prompt line listing them, so the AI knows the targets up front.
Pure planning lives in broadcast_plan.py.
"""
from __future__ import annotations

import asyncio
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
    dev_reg = dr.async_get(hass)
    labelled_devices = {d.id for d in dr.async_entries_for_label(dev_reg, label_id)}
    entities = {e.entity_id: e for e in er.async_entries_for_label(ent_reg, label_id)}
    for device_id in labelled_devices:
        for e in er.async_entries_for_device(ent_reg, device_id):
            entities.setdefault(e.entity_id, e)
    entities = list(entities.values())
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
    targets = plan_targets(
        label_id, entities, device_areas, area_names, friendly, labelled_devices
    )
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


# How long to wait for a play call to fail fast (busy satellite, bad engine)
# before letting it play in the background. Same idea as HA's BroadcastTool:
# an announce blocks until it has been spoken, which can outlast the add-on's
# callback timeout.
PLAY_ERROR_WAIT_S = 1.0
_MEDIA_ANNOUNCE = 1048576  # MediaPlayerEntityFeature.MEDIA_ANNOUNCE


def _play_call(hass: HomeAssistant, device: dict[str, Any], message: str, voice: dict[str, Any]):
    """(domain, service, data) to speak `message` on one device."""
    entity_id = device["entity_id"]
    if device["domain"] == "assist_satellite":
        return "assist_satellite", "announce", {"entity_id": entity_id, "message": message}
    from homeassistant.components.tts import generate_media_source_id

    options = {"voice": voice["tts_voice"]} if voice.get("tts_voice") else None
    # Works for tts.* entities and legacy engine ids alike (unlike tts.speak).
    media_id = generate_media_source_id(
        hass, message, voice.get("tts_engine"), voice.get("tts_language"), options
    )
    data: dict[str, Any] = {
        "entity_id": entity_id,
        "media_content_id": media_id,
        "media_content_type": "music",
    }
    state = hass.states.get(entity_id)
    if state is not None and int(state.attributes.get("supported_features") or 0) & _MEDIA_ANNOUNCE:
        data["announce"] = True
    return "media_player", "play_media", data


async def broadcast_play(
    hass: HomeAssistant, args: dict[str, Any], ha_token: str | None = None
) -> dict[str, Any]:
    """Primitive `_broadcast_play` {message, entity_ids}: speak on labelled devices.

    The label is checked again here: an entity id that is not a broadcast
    target is refused, whatever the caller sent. Calls start together; each
    gets PLAY_ERROR_WAIT_S to fail, then keeps playing in the background.
    `_source_device_id` (set by the tool callback from the turn's LLM context)
    is the device the person speaks to: skipped when other targets play.
    Returns {"started": [...], "failed": [{"entity_id", "error"}], "here": [...]}.
    """
    message = str(args.get("message") or "").strip()
    wanted = [str(e) for e in args.get("entity_ids") or []]
    if not message or not wanted:
        return {"success": False, "error": "message and entity_ids are required"}
    targets = {t["entity_id"]: t for t in collect_broadcast_targets(hass)}
    voice = house_voice(hass)
    failed: list[dict[str, str]] = []
    here: list[str] = []
    tasks: dict[str, asyncio.Task] = {}
    wanted = list(dict.fromkeys(wanted))
    playable = [e for e in wanted if e in targets]
    source = args.get("_source_device_id")
    ent_reg = er.async_get(hass) if source and len(playable) > 1 else None
    for entity_id in wanted:
        device = targets.get(entity_id)
        if device is None:
            failed.append({"entity_id": entity_id, "error": "not a broadcast device"})
            continue
        if ent_reg is not None and getattr(ent_reg.async_get(entity_id), "device_id", None) == source:
            # The person is talking to this device: an announce here would cut
            # its own reply (HA's BroadcastTool skips it too). Only when the
            # broadcast also goes elsewhere.
            here.append(entity_id)
            continue
        try:
            domain, service, data = _play_call(hass, device, message, voice)
        except Exception as err:  # noqa: BLE001 - e.g. no TTS engine
            failed.append({"entity_id": entity_id, "error": str(err) or type(err).__name__})
            continue
        tasks[entity_id] = hass.async_create_task(
            hass.services.async_call(domain, service, data, blocking=True),
            f"nexx_broadcast_{entity_id}",
        )
    if tasks:
        await asyncio.wait(set(tasks.values()), timeout=PLAY_ERROR_WAIT_S)
    started: list[str] = []
    for entity_id, task in tasks.items():
        if task.done() and task.exception() is not None:
            err = task.exception()
            failed.append({"entity_id": entity_id, "error": str(err) or type(err).__name__})
        else:
            started.append(entity_id)
    # No message text in logs (GDPR).
    _LOGGER.info("Broadcast: started=%s failed=%d here=%s", started, len(failed), here)
    return {"success": True, "data": {"started": started, "failed": failed, "here": here}}
