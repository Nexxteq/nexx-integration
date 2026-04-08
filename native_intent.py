"""Native intent resolution via Home Assistant's built-in conversation agent.

Tries HA's built-in intent engine (Assist) before forwarding to the LLM.
Handles simple commands like 'turn on the kitchen light' in <50ms without
any LLM cost. Fail-open: returns None on any failure, falling through to LLM.
"""

from __future__ import annotations

import logging
import time

from homeassistant.components import conversation
from homeassistant.components.conversation import HOME_ASSISTANT_AGENT
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers.intent import IntentResponseType

_LOGGER = logging.getLogger(__name__)


async def try_native_intent(
    hass: HomeAssistant,
    text: str,
    context: Context | None = None,
    language: str | None = None,
    device_id: str | None = None,
) -> str | None:
    """Try HA's built-in conversation agent for simple commands.

    Args:
        hass: Home Assistant instance.
        text: User's message text.
        context: HA context (user, auth).
        language: Language code (defaults to HA config language).
        device_id: Device originating the request.

    Returns:
        Response speech text if native intent handled successfully, None otherwise.
    """
    if not language:
        language = hass.config.language

    start = time.monotonic()
    try:
        result = await conversation.async_converse(
            hass=hass,
            text=text,
            conversation_id=None,
            context=context,
            language=language,
            agent_id=HOME_ASSISTANT_AGENT,
            device_id=device_id,
        )

        elapsed_ms = (time.monotonic() - start) * 1000
        response = result.response

        if response.response_type == IntentResponseType.ACTION_DONE:
            speech = response.speech.get("plain", {}).get("speech", "")
            if speech:
                _LOGGER.info(
                    "Native intent handled: '%s' -> '%s' (%.0fms)",
                    text[:80],
                    speech[:80],
                    elapsed_ms,
                )
                return speech

        _LOGGER.info(
            "Native intent miss: '%s' (type=%s, %.0fms)",
            text[:80],
            response.response_type,
            elapsed_ms,
        )
        return None

    except Exception as e:
        elapsed_ms = (time.monotonic() - start) * 1000
        _LOGGER.warning(
            "Native intent check failed: %s (%.0fms)", e, elapsed_ms
        )
        return None
