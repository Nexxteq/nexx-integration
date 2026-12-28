"""Nexx Panel media players (card #87). See panel.py for the WebSocket side."""
from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    async_process_play_media_url,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .const import DOMAIN
from .core.panel_registry import message_from_media_id
from .panel import PanelHub, async_setup_panels

_LOGGER = logging.getLogger(__name__)

# Back to idle if the panel never acks (it went away mid-announcement).
ACK_TIMEOUT_S = 120


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    hub = await async_setup_panels(hass)
    entities: dict[str, NexxPanelPlayer] = {}

    @callback
    def on_record(record: dict[str, Any]) -> str | None:
        """Create the entity of a new panel, or update its name/area."""
        panel_id = record["panel_id"]
        if (entity := entities.get(panel_id)) is not None:
            entity.apply_record(record)
            return entity.entity_id
        entity = NexxPanelPlayer(hub, record)
        entities[panel_id] = entity
        async_add_entities([entity])
        return entity.entity_id  # set once added; the panel only needs it for logs

    @callback
    def on_remove(panel_id: str) -> None:
        entities.pop(panel_id, None)
        dev_reg = dr.async_get(hass)
        if device := dev_reg.async_get_device(identifiers={(DOMAIN, f"panel_{panel_id}")}):
            dev_reg.async_remove_device(device.id)  # removes its entity too

    hub.on_record = on_record
    hub.on_remove = on_remove
    for record in list(hub.records.values()):
        on_record(record)

    @callback
    def _unload() -> None:
        hub.on_record = None
        hub.on_remove = None

    entry.async_on_unload(_unload)


class NexxPanelPlayer(MediaPlayerEntity):
    """One Nexx Panel: plays what HA sends it (announcements, TTS)."""

    _attr_has_entity_name = True
    _attr_name = None
    _attr_should_poll = False
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA | MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    )

    def __init__(self, hub: PanelHub, record: dict[str, Any]) -> None:
        self._hub = hub
        self._panel_id = record["panel_id"]
        self._record = record
        self._attr_unique_id = f"panel_{self._panel_id}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"panel_{self._panel_id}")},
            name=f"Nexx Panel {record['name']}",
            manufacturer="Nexxteq",
            model="Nexx Panel",
        )
        self._playing_id: str | None = None
        self._cancel_timeout: CALLBACK_TYPE | None = None

    @property
    def available(self) -> bool:
        return self._panel_id in self._hub.subscribers

    @property
    def state(self) -> MediaPlayerState:
        return MediaPlayerState.PLAYING if self._playing_id else MediaPlayerState.IDLE

    async def async_added_to_hass(self) -> None:
        self._hub.listeners[self._panel_id] = self._on_hub
        self._apply_area()

    async def async_will_remove_from_hass(self) -> None:
        if self._hub.listeners.get(self._panel_id) == self._on_hub:
            self._hub.listeners.pop(self._panel_id, None)
        self._clear_timeout()

    @callback
    def apply_record(self, record: dict[str, Any]) -> None:
        self._record = record
        dev_reg = dr.async_get(self.hass)
        if device := dev_reg.async_get_device(identifiers={(DOMAIN, f"panel_{self._panel_id}")}):
            if not device.name_by_user and device.name != f"Nexx Panel {record['name']}":
                dev_reg.async_update_device(device.id, name=f"Nexx Panel {record['name']}")
        self._apply_area()

    @callback
    def _apply_area(self) -> None:
        """Put the device in the panel's room, unless someone already chose one."""
        area_id = self._record.get("area_id")
        if not area_id or ar.async_get(self.hass).async_get_area(area_id) is None:
            return
        dev_reg = dr.async_get(self.hass)
        device = dev_reg.async_get_device(identifiers={(DOMAIN, f"panel_{self._panel_id}")})
        if device is not None and device.area_id is None:
            dev_reg.async_update_device(device.id, area_id=area_id)

    @callback
    def _on_hub(self, what: str, value: Any) -> None:
        if what == "ack" and value == self._playing_id:
            self._finish()
        elif what == "available":
            if not value:
                self._finish()
            self.async_write_ha_state()

    async def async_play_media(self, media_type: str, media_id: str, **kwargs: Any) -> None:
        send = self._hub.subscribers.get(self._panel_id)
        if send is None:
            raise RuntimeError("The Nexx Panel is not connected")
        message = message_from_media_id(media_id)
        if media_source.is_media_source_id(media_id):
            play = await media_source.async_resolve_media(self.hass, media_id, self.entity_id)
            media_id = play.url
        url = async_process_play_media_url(self.hass, media_id, allow_relative_url=True)
        announce_id = uuid4().hex[:8]
        self._playing_id = announce_id
        self._clear_timeout()
        self._cancel_timeout = async_call_later(self.hass, ACK_TIMEOUT_S, self._timed_out)
        send({
            "type": "announce",
            "id": announce_id,
            "url": url,
            "message": message,
            "announce": bool(kwargs.get("announce")),
        })
        self.async_write_ha_state()

    @callback
    def _timed_out(self, _now: Any) -> None:
        self._cancel_timeout = None
        self._finish()

    @callback
    def _finish(self) -> None:
        self._clear_timeout()
        if self._playing_id is not None:
            self._playing_id = None
            self.async_write_ha_state()

    @callback
    def _clear_timeout(self) -> None:
        if self._cancel_timeout is not None:
            self._cancel_timeout()
            self._cancel_timeout = None
