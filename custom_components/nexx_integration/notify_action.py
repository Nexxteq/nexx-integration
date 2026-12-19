"""Registers the nexx_integration.send_notification action (see core/notify.py)."""
from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DEFAULT_NEXX_API_URL, DOMAIN
from .core.notify import NotifyError, build_send_body, get_access_token, post_send

SERVICE_SEND_NOTIFICATION = "send_notification"

SEND_NOTIFICATION_SCHEMA = vol.Schema(
    {
        vol.Required("title"): cv.string,
        vol.Required("message"): cv.string,
        vol.Optional("critical", default=False): cv.boolean,
        vol.Optional("user_ids", default=[]): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("data", default={}): vol.Schema({cv.string: cv.string}),
    }
)


def setup_notify_action(hass: HomeAssistant, entry: ConfigEntry) -> None:
    async def _handle(call: ServiceCall) -> None:
        nexx_api_url = hass.data.get(DOMAIN, {}).get("nexx_api_url", DEFAULT_NEXX_API_URL)
        try:
            token = await get_access_token(hass)
            await post_send(
                async_get_clientsession(hass), nexx_api_url, token, build_send_body(dict(call.data))
            )
        except NotifyError as err:
            raise HomeAssistantError(str(err)) from err

    hass.services.async_register(
        DOMAIN, SERVICE_SEND_NOTIFICATION, _handle, schema=SEND_NOTIFICATION_SCHEMA
    )
    entry.async_on_unload(lambda: hass.services.async_remove(DOMAIN, SERVICE_SEND_NOTIFICATION))
