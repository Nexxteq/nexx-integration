"""Nexx Panel as an HA media player (card #87, panel contract v1).

The panel app (wall tablet) keeps a WebSocket to HA as its own, non-admin HA
user. After login it calls:

  nexx_integration/panel/register  {panel_id, name, area_id?}
  nexx_integration/panel/subscribe {panel_id}  -> events {type: "announce", id, url, message, announce}
  nexx_integration/panel/ack       {panel_id, announce_id}  (playback finished)
  nexx_integration/panel/unregister {panel_id}  (removes the panel, its entity and device)

Each registered panel is a `media_player.nexx_panel_<name>` (a device the
installer can label and that starts in the panel's room). Anything that plays
on it (tts.speak, media_player.play_media, the broadcast tool) is sent down the
subscription. Only the user that registered a panel can subscribe to it.
Rules (pure) live in core/panel_registry.py; contract in docs/contracts/panel-contract.md.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .core.panel_registry import owner_error, plan_register

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "nexx_integration.panels"
STORAGE_VERSION = 1
DATA_KEY = f"{DOMAIN}_panels"


class PanelHub:
    """Registered panels, their live subscription, and the entity factory."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.records: dict[str, dict[str, Any]] = {}
        # panel_id -> send(event) of the current subscriber
        self.subscribers: dict[str, Callable[[dict[str, Any]], None]] = {}
        # set by the media_player platform: creates/updates the entity of a record
        self.on_record: Callable[[dict[str, Any]], None] | None = None
        # panel_id -> entity listener (availability / ack)
        self.listeners: dict[str, Callable[[str, Any], None]] = {}
        # set by the media_player platform: removes the entity + device of a panel
        self.on_remove: Callable[[str], None] | None = None

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.records = {
            r["panel_id"]: r
            for r in data.get("panels", [])
            if isinstance(r, dict) and isinstance(r.get("panel_id"), str)
        }

    async def async_save(self) -> None:
        await self._store.async_save({"panels": list(self.records.values())})

    def notify(self, panel_id: str, what: str, value: Any = None) -> None:
        if listener := self.listeners.get(panel_id):
            listener(what, value)


@callback
def _hub(hass: HomeAssistant) -> PanelHub | None:
    return hass.data.get(DATA_KEY)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "nexx_integration/panel/register",
        vol.Required("panel_id"): str,
        vol.Required("name"): str,
        vol.Optional("area_id"): vol.Any(str, None),
    }
)
@websocket_api.async_response
async def ws_register(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    hub = _hub(hass)
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "Nexx Integration is not set up")
        return
    record, err = plan_register(
        hub.records, msg["panel_id"], msg["name"], connection.user.id, msg.get("area_id")
    )
    if err:
        connection.send_error(msg["id"], err, err.replace("_", " "))
        return
    hub.records[record["panel_id"]] = record
    await hub.async_save()
    entity_id = None
    if hub.on_record is not None:
        entity_id = hub.on_record(record)
    _LOGGER.info("Nexx Panel registered: %s (%s)", record["panel_id"], entity_id)
    connection.send_result(msg["id"], {"panel_id": record["panel_id"], "entity_id": entity_id})


@websocket_api.websocket_command(
    {vol.Required("type"): "nexx_integration/panel/subscribe", vol.Required("panel_id"): str}
)
@callback
def ws_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    hub = _hub(hass)
    panel_id = msg["panel_id"]
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "Nexx Integration is not set up")
        return
    if err := owner_error(hub.records, panel_id, connection.user.id):
        connection.send_error(msg["id"], err, err.replace("_", " "))
        return
    msg_id = msg["id"]

    def send(event: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg_id, event))

    hub.subscribers[panel_id] = send  # the newest connection wins

    @callback
    def unsubscribe() -> None:
        if hub.subscribers.get(panel_id) is send:
            hub.subscribers.pop(panel_id, None)
            hub.notify(panel_id, "available", False)

    connection.subscriptions[msg_id] = unsubscribe
    connection.send_result(msg_id)
    hub.notify(panel_id, "available", True)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "nexx_integration/panel/ack",
        vol.Required("panel_id"): str,
        vol.Required("announce_id"): str,
    }
)
@callback
def ws_ack(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    hub = _hub(hass)
    if hub is None or owner_error(hub.records, msg["panel_id"], connection.user.id):
        connection.send_error(msg["id"], "not_owner", "not owner")
        return
    hub.notify(msg["panel_id"], "ack", msg["announce_id"])
    connection.send_result(msg["id"])


@websocket_api.websocket_command(
    {vol.Required("type"): "nexx_integration/panel/unregister", vol.Required("panel_id"): str}
)
@websocket_api.async_response
async def ws_unregister(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    hub = _hub(hass)
    panel_id = msg["panel_id"]
    if hub is None:
        connection.send_error(msg["id"], "not_ready", "Nexx Integration is not set up")
        return
    # The owner, or an HA admin (an installer removing an old panel).
    err = owner_error(hub.records, panel_id, connection.user.id)
    if err == "not_registered" or (err and not connection.user.is_admin):
        connection.send_error(msg["id"], err, err.replace("_", " "))
        return
    hub.records.pop(panel_id, None)
    hub.subscribers.pop(panel_id, None)
    await hub.async_save()
    if hub.on_remove is not None:
        hub.on_remove(panel_id)
    _LOGGER.info("Nexx Panel removed: %s", panel_id)
    connection.send_result(msg["id"])


async def async_setup_panels(hass: HomeAssistant) -> PanelHub:
    """Load the panels and register the WebSocket commands (once per HA run)."""
    hub = _hub(hass)
    if hub is None:
        hub = PanelHub(hass)
        await hub.async_load()
        hass.data[DATA_KEY] = hub
        websocket_api.async_register_command(hass, ws_register)
        websocket_api.async_register_command(hass, ws_subscribe)
        websocket_api.async_register_command(hass, ws_ack)
        websocket_api.async_register_command(hass, ws_unregister)
    return hub
