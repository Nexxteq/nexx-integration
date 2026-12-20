"""Config flow for Nexx Integration (Slim Integration)."""

from __future__ import annotations

import logging
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_LLM_HASS_API
from homeassistant.core import callback
from homeassistant.helpers import llm
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_ADDON_URL,
    CONF_LIVEKIT_API_KEY,
    CONF_LIVEKIT_API_SECRET,
    CONF_LIVEKIT_URL,
    CONF_NEXX_API_URL,
    DEFAULT_ADDON_URL,
    DEFAULT_NEXX_API_URL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


async def _validate_addon_url(url: str) -> bool:
    """Validate that the add-on is reachable."""
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{url.rstrip('/')}/api/health",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("status") == "ok"
    except Exception as e:
        _LOGGER.warning("Failed to validate add-on URL: %s", e)
    return False


class HomeGenerativeAgentSlimConfigFlow(
    config_entries.ConfigFlow, domain=DOMAIN
):
    """Config flow for Nexx Integration."""

    VERSION = 1

    async def async_step_hassio(self, discovery_info: Any) -> config_entries.ConfigFlowResult:
        """Supervisor discovery from the Nexx Remote Access add-on (card #37).

        Only its address and shared secret are kept, in memory (Supervisor re-sends discovery on
        every HA start). No config entry is created or changed, so nothing reloads.
        """
        from .core.remote_access import store_discovery

        if store_discovery(
            self.hass,
            getattr(discovery_info, "config", None) or {},
            getattr(discovery_info, "slug", None),
        ):
            return self.async_abort(reason="remote_access_ready")
        return self.async_abort(reason="not_supported")

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle initial configuration step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            # Reachability is checked for logging only — it must NOT block entry
            # creation. On a fresh install the add-on cannot fully start until
            # this integration registers /api/hga/tools, so gating setup on the
            # add-on being up creates a mutual startup deadlock. async_setup_entry
            # already treats an unreachable add-on as a non-fatal warning and
            # brings up the tools endpoint regardless.
            addon_url = user_input.get(CONF_ADDON_URL, DEFAULT_ADDON_URL)
            if not await _validate_addon_url(addon_url):
                _LOGGER.warning(
                    "Add-on not reachable at %s during setup; creating the entry "
                    "anyway so /api/hga/tools registers and the add-on can start. "
                    "HTTP chat will begin working once the add-on is up; verify "
                    "the URL if it stays unavailable.",
                    addon_url,
                )
            return self.async_create_entry(
                title="Nexx Integration",
                data=user_input,
            )

        # Build schema
        data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_ADDON_URL, default=DEFAULT_ADDON_URL
                ): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.URL)
                ),
                vol.Optional(
                    CONF_NEXX_API_URL,
                    default=DEFAULT_NEXX_API_URL,
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_LLM_HASS_API, default="assist"
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            {"label": api.name, "value": api.id}
                            for api in llm.async_get_apis(self.hass)
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                # LiveKit settings (optional - for voice mode)
                vol.Optional(CONF_LIVEKIT_URL): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.URL)
                ),
                vol.Optional(CONF_LIVEKIT_API_KEY): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT)
                ),
                vol.Optional(CONF_LIVEKIT_API_SECRET): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=data_schema,
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Get options flow handler."""
        return HomeGenerativeAgentOptionsFlow()


class HomeGenerativeAgentOptionsFlow(config_entries.OptionsFlow):
    """Options flow for Nexx Integration."""

    # Do NOT set self.config_entry here. Home Assistant provides it as a
    # read-only property on OptionsFlow; assigning it was deprecated in
    # 2024.11 and raises as of 2025.12 (the source of the "Config flow could
    # not be loaded: 500" when opening the Configure dialog).

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle options step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            # Non-blocking reachability check (same rationale as the initial
            # setup step): never trap the user in a broken state just because
            # the add-on happens to be down while they reconfigure.
            addon_url = user_input.get(
                CONF_ADDON_URL,
                self.config_entry.data.get(CONF_ADDON_URL, DEFAULT_ADDON_URL),
            )
            if not await _validate_addon_url(addon_url):
                _LOGGER.warning(
                    "Add-on not reachable at %s while saving options; saving "
                    "anyway. Verify the URL if HTTP chat stays unavailable.",
                    addon_url,
                )
            return self.async_create_entry(title="", data=user_input)

        # Helper to get current value from options or data
        def get_current(key: str, default: Any = None) -> Any:
            return self.config_entry.options.get(
                key, self.config_entry.data.get(key, default)
            )

        # Build schema with current values
        data_schema = vol.Schema(
            {
                vol.Required(
                    CONF_ADDON_URL,
                    default=get_current(CONF_ADDON_URL, DEFAULT_ADDON_URL),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_NEXX_API_URL,
                    default=get_current(CONF_NEXX_API_URL, DEFAULT_NEXX_API_URL),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_LLM_HASS_API,
                    default=get_current(CONF_LLM_HASS_API, "assist"),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            {"label": api.name, "value": api.id}
                            for api in llm.async_get_apis(self.hass)
                        ],
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                # LiveKit settings (optional - for voice mode)
                vol.Optional(
                    CONF_LIVEKIT_URL,
                    description={"suggested_value": get_current(CONF_LIVEKIT_URL)},
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_LIVEKIT_API_KEY,
                    description={"suggested_value": get_current(CONF_LIVEKIT_API_KEY)},
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_LIVEKIT_API_SECRET,
                    description={"suggested_value": get_current(CONF_LIVEKIT_API_SECRET)},
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            }
        )

        return self.async_show_form(
            step_id="init",
            data_schema=data_schema,
            errors=errors,
        )
