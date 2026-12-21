"""LLM tools platform: offers this integration's intents to the AI.

HA >= 2026.12 builds the Assist API's tools from each integration's llm.py
platform. Older HA offered every registered intent on its own and never loads
this file. Imports are guarded so an HA without these names leaves the tool out
instead of failing.
"""

from __future__ import annotations

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import intent

from .const import DOMAIN
from .intents import CLIMATE_DOMAIN, INTENT_SET_HVAC_MODE

try:
    from homeassistant.components.homeassistant import async_should_expose
    from homeassistant.components.llm import LLMTools
    from homeassistant.helpers.llm import (
        LLM_API_ASSIST,
        IntentTool,
        ToolAnnotations,
    )
except ImportError:  # pragma: no cover - older HA
    LLMTools = None

LLM_INTENTS = {INTENT_SET_HVAC_MODE: "Set climate mode"}


@callback
def async_get_tools(hass: HomeAssistant, llm_context, api_id: str):
    """Return the climate mode tool when the assistant has a climate entity."""
    if LLMTools is None or api_id != LLM_API_ASSIST or not llm_context.assistant:
        return None

    if not any(
        async_should_expose(hass, llm_context.assistant, state.entity_id)
        for state in hass.states.async_all(CLIMATE_DOMAIN)
    ):
        return None

    tools = [
        IntentTool(
            f"{DOMAIN}__{handler.intent_type}",
            handler,
            title=LLM_INTENTS[handler.intent_type],
            integration=DOMAIN,
            # Setting the same mode twice changes nothing more.
            annotations=ToolAnnotations(idempotent=True, open_world=False),
        )
        for handler in intent.async_get(hass)
        if handler.intent_type in LLM_INTENTS
    ]
    return LLMTools(tools=tools) if tools else None
