"""GET /api/hga/capabilities: whether the add-on can answer chat messages."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aiohttp import web

from homeassistant.components.http import HomeAssistantView

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


class HGACapabilitiesView(HomeAssistantView):
    """Tells the app if the chat is usable (null = the add-on gave no answer).

    Any logged-in user may ask: non-admins use the chat too. The add-on client
    is looked up on every request and never kept here: a reload registers this
    view again, but the first registered route keeps answering.
    """

    url = "/api/hga/capabilities"
    name = "api:hga:capabilities"
    requires_auth = True

    def __init__(self, hass: HomeAssistant, domain: str) -> None:
        """Initialize the view."""
        self._hass = hass
        self._domain = domain

    async def get(self, request: web.Request) -> web.Response:
        """Ask the add-on on every request; nothing is stored."""
        value = None
        for entry in self._hass.config_entries.async_entries(self._domain):
            runtime_data = getattr(entry, "runtime_data", None)
            if runtime_data is not None:
                value = await runtime_data.addon_client.chat_available()
                break
        return web.json_response({"chat_available": value})
