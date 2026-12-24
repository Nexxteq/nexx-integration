"""Conversation agent for Nexx Integration (Slim Integration).

This agent proxies conversation requests to the HGA Add-on.

DEPRECATED: This conversation entity is provided for backward compatibility
with HA's conversation API. For Flutter apps, use /api/hga/chat instead
which provides the same functionality with a simpler API.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components import conversation
from homeassistant.components.conversation import trace
from homeassistant.const import CONF_LLM_HASS_API, MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, intent, llm
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .floor_context import enrich_api_prompt
from .prompt_compact import is_excluded_tool
from .native_intent import try_native_intent
from .core.chat_history import asks_follow_up, history_messages
from .core.identity import identity_for_conversation
from .core.runtime import LLM_API_RELEASE_DELAY_SECONDS
from .core.speaker import extra_prompt

if TYPE_CHECKING:
    from .core.runtime import HGAConfigEntry

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: HGAConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up conversation entity."""
    agent = HGAConversationEntity(config_entry)
    async_add_entities([agent])


class HGAConversationEntity(
    conversation.ConversationEntity,
    conversation.AbstractConversationAgent,
):
    """Conversation entity that proxies to the HGA Add-on.

    DEPRECATED: Use /api/hga/chat for Flutter apps instead.
    This entity is kept for compatibility with HA's conversation API.
    """

    _attr_has_entity_name = True
    _attr_name = None
    _attr_supported_languages = MATCH_ALL

    def __init__(self, entry: HGAConfigEntry) -> None:
        """Initialize the conversation entity."""
        self.entry = entry
        self._attr_unique_id = entry.entry_id
        self._attr_device_info = dr.DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Nexx Integration",
            model="Slim Integration",
            entry_type=dr.DeviceEntryType.SERVICE,
        )

    @property
    def supported_languages(self) -> list[str] | str:
        """Return supported languages."""
        return MATCH_ALL

    async def async_added_to_hass(self) -> None:
        """Register as conversation agent when added."""
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister as conversation agent when removed."""
        conversation.async_unset_agent(self.hass, self.entry)
        await super().async_will_remove_from_hass()

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Process a conversation turn via the add-on.

        HA's ConversationEntity.async_process opens the chat session and its
        chat log (kept 5 minutes per conversation_id; a voice satellite reuses
        the id for its follow-up) and has already added this user turn. The
        log's earlier turns go to the add-on as history, and a reply that ends
        with a question asks the satellite to listen again (no wake word).
        """
        options = self.entry.options or self.entry.data
        llm_api_id = options.get(CONF_LLM_HASS_API, "assist")

        conversation_id = chat_log.conversation_id

        # Who is this? HA context user, else the voice speaker (Assist Speaker ID,
        # optional), else nobody. Same three values the app chat path sends.
        identity = await identity_for_conversation(self.hass, user_input)
        user_id = identity.user_id
        _LOGGER.debug(
            "Conversation identity: source=%s token=%s",
            identity.source,
            bool(identity.ha_token),
        )

        # Get runtime data
        runtime_data = self.entry.runtime_data
        addon_client = runtime_data.addon_client

        # NATIVE INTENT PRE-PASS DISABLED — every request now routes through the
        # cloud LLM path (pure cloud route). To re-enable, uncomment this block.
        # native_response = await try_native_intent(
        #     hass=self.hass,
        #     text=user_input.text,
        #     context=user_input.context,
        #     language=user_input.language,
        #     device_id=user_input.device_id,
        # )
        # if native_response:
        #     # Keep the exchange in the chat log: the next turn sends it as history
        #     chat_log.async_add_assistant_content_without_tools(
        #         conversation.AssistantContent(
        #             agent_id=self.entity_id, content=native_response
        #         )
        #     )
        #     intent_response = intent.IntentResponse(language=user_input.language)
        #     intent_response.async_set_speech(native_response)
        #     return conversation.ConversationResult(
        #         response=intent_response,
        #         conversation_id=conversation_id,
        #     )

        # Register LLM API for tool callbacks
        # The add-on will call /api/hga/tool_callback/{conversation_id}
        llm_api = None
        try:
            llm_context = llm.LLMContext(
                platform=DOMAIN,
                context=identity.context,
                language=user_input.language,
                assistant=conversation.DOMAIN,
                device_id=user_input.device_id,
            )
            llm_api = await llm.async_get_api(self.hass, llm_api_id, llm_context)
            runtime_data.register_llm_api(conversation_id, llm_api)
            _LOGGER.debug("Registered LLM API for conversation %s", conversation_id)
        except Exception as e:
            _LOGGER.warning("Failed to register LLM API: %s", e)

        try:
            # Trace the request
            trace.async_conversation_trace_append(
                trace.ConversationTraceEventType.AGENT_DETAIL,
                {"text": user_input.text},
            )

            # Extract context metadata if available
            context_metadata: dict[str, Any] = {}
            if hasattr(user_input, "extra_data") and isinstance(user_input.extra_data, dict):
                context_metadata = user_input.extra_data.get("context_metadata", {})
            if not context_metadata and hasattr(runtime_data, "get_context_metadata"):
                context_metadata = runtime_data.get_context_metadata(conversation_id) or {}

            # Get tools from LLM API to push with the request
            if llm_api and llm_api.tools:
                from . import _format_tool_for_openai

                pushed_tools = [
                    _format_tool_for_openai(tool, llm_api.custom_serializer)
                    for tool in llm_api.tools
                    if not is_excluded_tool(tool.name)
                ]
                pushed_api_prompt = enrich_api_prompt(self.hass, llm_api.api_prompt)
                turn_prompt = extra_prompt(
                    getattr(user_input, "extra_system_prompt", None)
                )
                if turn_prompt:
                    pushed_api_prompt = f"{pushed_api_prompt}\n\n{turn_prompt}"
            else:
                pushed_tools = None
                pushed_api_prompt = ""

            # Call add-on with pushed tools. ha_token is minted from the user's
            # existing Nexxteq app login ("" when there is none: scene tools then
            # fail as before, HA-native tools still work via the llm_api).
            response_text = await addon_client.conversation(
                text=user_input.text,
                conversation_id=conversation_id,
                user_id=user_id,
                context_metadata=context_metadata,
                ha_token=identity.ha_token,
                ha_tools=pushed_tools,
                ha_api_prompt=pushed_api_prompt,
                language=user_input.language,
                messages=history_messages(chat_log.content),
            )

            chat_log.async_add_assistant_content_without_tools(
                conversation.AssistantContent(
                    agent_id=self.entity_id, content=response_text
                )
            )

            # Build response
            intent_response = intent.IntentResponse(language=user_input.language)
            intent_response.async_set_speech(response_text)

            return conversation.ConversationResult(
                response=intent_response,
                conversation_id=conversation_id,
                continue_conversation=asks_follow_up(response_text),
            )

        except Exception as e:
            _LOGGER.exception("Conversation processing failed")

            intent_response = intent.IntentResponse(language=user_input.language)
            intent_response.async_set_error(
                intent.IntentResponseErrorCode.UNKNOWN,
                f"Error communicating with AI agent: {e}",
            )

            return conversation.ConversationResult(
                response=intent_response,
                conversation_id=conversation_id,
            )

        finally:
            # Release the LLM API a little after the reply: the add-on may
            # still run late tool calls for this turn (card #74).
            if llm_api:
                self.hass.loop.call_later(
                    LLM_API_RELEASE_DELAY_SECONDS,
                    runtime_data.release_llm_api,
                    conversation_id,
                    llm_api,
                )
