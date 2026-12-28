"""Nexx Integration - Slim Integration.

This is a thin integration that communicates with the HGA Add-on
for AI processing. All LLM logic runs in the add-on.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from aiohttp import web

from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import CoreState, Event, HomeAssistant, callback
from homeassistant.helpers import llm
from homeassistant.loader import async_get_integration

from .const import (
    CONF_ADDON_URL,
    CONF_INSTANCE_ID,
    CONF_INSTANCE_SECRET,
    CONF_LIVEKIT_API_KEY,
    CONF_LIVEKIT_API_SECRET,
    CONF_LIVEKIT_URL,
    CONF_NEXX_API_URL,
    DEFAULT_ADDON_URL,
    DEFAULT_NEXX_API_URL,
    DOMAIN,
)
from .core.addon_client import AddonClient, body_language
from .core.api_proxy import NexxApiProxyView
from .core.remote_access import RemoteAccessView
from .core.identity import identity_from_request
from .core.ha_primitives import (
    call_service,
    get_states,
    read_automations_file,
    read_automations_file_for_tool,
    read_automations_strict,
    write_and_reload_automations,
    delete_automation_entry,
    upsert_automation,
    set_sensor_state,
    query_history,
    get_camera_image,
)
from .core.automation_merge import config_hash
from .core.app_report_view import HGAAppReportView
from .core.capabilities_view import HGACapabilitiesView
from .core.runtime import LLM_API_RELEASE_DELAY_SECONDS, HGAData
from .core import timer_legacy
from .core.timer_contract import legacy_cancel_args
from .core.voice_session import HGAVoiceSessionView
from .native_intent import try_native_intent
from .label_exposure import setup_label_exposure
from .notify_action import setup_notify_action
from .onboarding_actions import setup_onboarding
from .floor_context import enrich_api_prompt
from .broadcast import async_ensure_broadcast_label, broadcast_play, broadcast_targets
from .prompt_compact import is_excluded_tool
from .tool_schema import is_json_serializable, schema_to_openapi, tool_result_to_json

if TYPE_CHECKING:
    from .core.runtime import HGAConfigEntry

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.CONVERSATION, Platform.MEDIA_PLAYER]

TIMER_PRIMITIVES = {
    "_timer_create": "async_create",
    "_timer_list": "async_list",
    "_timer_cancel": "async_cancel",
}


_SPOKEN_SERVICES = {("tts", "speak"), ("assist_satellite", "announce"),
                    ("notify", "send_message")}


def _redact_tool_args(tool_name: str, tool_args: Any) -> Any:
    """tool_args for the log, without spoken message text (card #87, GDPR)."""
    if not isinstance(tool_args, dict):
        return tool_args
    if tool_name == "_broadcast_play" and "message" in tool_args:
        return {**tool_args, "message": "<redacted>"}
    data = tool_args.get("service_data")
    if (
        tool_name == "_call_service"
        and isinstance(data, dict)
        and "message" in data
        and (tool_args.get("domain"), tool_args.get("service")) in _SPOKEN_SERVICES
    ):
        return {**tool_args, "service_data": {**data, "message": "<redacted>"}}
    return tool_args


def _is_privileged(request: web.Request) -> bool:
    """Return True iff the request is made by an admin user.

    This is the practical trust boundary for endpoints that must not be
    reachable by regular HA users:
    - Supervisor proxies add-on requests to HA Core as its own admin service
      user, so legitimate add-on calls satisfy this check.
    - Regular HA users (non-admin) are rejected.
    - HA admin users pass, which is acceptable since they already have root
      over the instance.

    NOTE: we can't match Bearer against `os.environ["SUPERVISOR_TOKEN"]` —
    HA Core's SUPERVISOR_TOKEN is distinct from the add-on's SUPERVISOR_TOKEN,
    and Supervisor strips the add-on's token when proxying to /core/api/*.
    """
    user = request.get("hass_user")
    return bool(user and getattr(user, "is_admin", False))


async def _read_automations_file(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Read and parse the automations.yaml file."""
    result = await read_automations_file(hass, {})
    if result["success"]:
        return result["data"]["automations"]
    return []


async def _delete_automation_by_id(hass: HomeAssistant, automation_id: str) -> bool:
    """Delete an automation from automations.yaml by ID."""
    result = await delete_automation_entry(hass, {"automation_id": automation_id})
    if not result["success"]:
        _LOGGER.warning("Automation %s not found for deletion", automation_id)
        return False

    _LOGGER.info("Deleted automation %s from automations.yaml", automation_id)

    # Notify Flutter app that automations changed (via state_changed event)
    hass.states.async_set(
        "sensor.nexx_automations_updated",
        datetime.now().isoformat(),
        {"reason": "deleted", "automation_id": automation_id},
    )
    _LOGGER.info("Updated sensor.nexx_automations_updated (automation deleted: %s)", automation_id)

    return True


def _create_automation_cleanup_handler(hass: HomeAssistant):
    """Create a cleanup event handler with hass captured in closure."""
    async def _handle_automation_cleanup(event: Event) -> None:
        """Handle cleanup event fired by timer automations to delete themselves."""
        automation_id = event.data.get("automation_id")
        if not automation_id:
            _LOGGER.warning("hga_automation_cleanup event missing automation_id")
            return

        await _delete_automation_by_id(hass, automation_id)

    return _handle_automation_cleanup



async def _cleanup_orphaned_timer_automations(hass: HomeAssistant) -> dict[str, Any]:
    """Delete old ``[HGA Timer…`` automations whose pool timer is idle or gone.

    Legacy (card #77): timers made by an older add-on. Paused is not an orphan.
    """
    automations = await _read_automations_file(hass)
    checked = [a for a in automations if timer_legacy.timer_of(a)]

    def _state_of(entity_id: str) -> str | None:
        state = hass.states.get(entity_id)
        return state.state if state else None

    deleted = []
    for item in timer_legacy.orphans(automations, _state_of):
        if await _delete_automation_by_id(hass, item["automation_id"]):
            deleted.append(item)
            _LOGGER.info(
                "Cleaned up orphaned timer automation: %s (timer %s, %s)",
                item["alias"], item["timer_entity_id"], item["reason"],
            )
    return {
        "success": True,
        "message": f"Deleted {len(deleted)} orphaned timer automation(s)",
        "checked_count": len(checked),
        "deleted_count": len(deleted),
        "deleted_automations": deleted,
    }


async def _legacy_cancel(hass: HomeAssistant, timer_entity_id: str) -> dict[str, Any]:
    """Old app cancel of a pool helper: cancel it and delete its automations."""
    try:
        await hass.services.async_call(
            "timer", "cancel", {"entity_id": timer_entity_id}, blocking=True
        )
    except Exception as err:  # helper may be gone; still clean the automation
        _LOGGER.warning("Legacy cancel of %s: %s", timer_entity_id, err)
    automations = await _read_automations_file(hass)
    deleted = [
        automation_id
        for automation_id in timer_legacy.automations_for(automations, timer_entity_id)
        if await _delete_automation_by_id(hass, automation_id)
    ]
    return {
        "success": True,
        "data": {"timer_entity_id": timer_entity_id, "deleted_automations": deleted},
    }


async def _timer_tool(
    hass: HomeAssistant, tool_name: Any, tool_args: Any
) -> dict[str, Any] | None:
    """Timer primitives (contract v1) and the old app's cancel; None = not a timer call."""
    if tool_name == "cancel_timed_action":
        contract_args = legacy_cancel_args(tool_name, tool_args)
        if contract_args is not None:
            tool_name, tool_args = "_timer_cancel", contract_args
        else:
            entity_id = tool_args.get("timer_entity_id") if isinstance(tool_args, dict) else None
            if timer_legacy.is_pool_helper(entity_id):
                return await _legacy_cancel(hass, entity_id)
            return {"success": False, "error": "Unknown timer", "code": "invalid_args"}
    if tool_name not in TIMER_PRIMITIVES:
        return None
    manager = hass.data.get(DOMAIN, {}).get("timers")
    if manager is None:
        return {"success": False, "error": "Timers not set up", "code": "timer_unavailable"}
    return await getattr(manager, TIMER_PRIMITIVES[tool_name])(tool_args)


def _format_tool_for_openai(
    tool: llm.Tool, custom_serializer: Any | None = None
) -> dict[str, Any]:
    """Format Home Assistant LLM tools to be compatible with OpenAI format."""
    tool_spec = {
        "name": tool.name,
        "parameters": schema_to_openapi(
            tool.parameters, custom_serializer=custom_serializer
        ),
    }
    if tool.description:
        tool_spec["description"] = tool.description
    return {"type": "function", "function": tool_spec}


class HGAToolsView(HomeAssistantView):
    """Endpoint for add-on to fetch available HA tools on-demand.

    This endpoint provides tool schemas and api_prompt for the add-on.
    Security credentials (instance_id, instance_secret) are ONLY returned
    if the request includes valid authentication (Bearer token).

    This prevents exposure of security credentials to unauthenticated clients
    while still allowing the add-on (which uses SUPERVISOR_TOKEN) to fetch them.
    """

    url = "/api/hga/tools"
    name = "api:hga:tools"
    requires_auth = False  # Tools can be fetched without auth, but secrets require it

    def __init__(self, hass: HomeAssistant, instance_id: str, instance_secret: str) -> None:
        """Initialize the view."""
        self._hass = hass
        self._instance_id = instance_id
        self._instance_secret = instance_secret

    async def get(self, request: web.Request) -> web.Response:
        """Return available HA tools and api_prompt.

        Response (unauthenticated):
        {
            "tools": [...],
            "api_prompt": "..."
        }

        Response (authenticated - with Bearer token):
        {
            "tools": [...],
            "api_prompt": "...",
            "instance_id": "...",
            "instance_secret": "..."
        }
        """
        try:
            # Create LLM context (no conversation-specific context needed)
            llm_context = llm.LLMContext(
                platform=DOMAIN,
                context=None,
                language=self._hass.config.language,
                assistant=CONVERSATION_DOMAIN,
                device_id=None,
            )

            # Get LLM API
            llm_api = await llm.async_get_api(self._hass, "assist", llm_context)

            # Format tools for OpenAI. Convert each tool independently and verify
            # it is JSON-serializable before committing it to the response, so a
            # single tool with an unconvertible schema can never take down the
            # whole endpoint (it is skipped and logged instead).
            ha_tools: list[dict[str, Any]] = []
            if llm_api and llm_api.tools:
                for tool in llm_api.tools:
                    if is_excluded_tool(tool.name):
                        continue
                    try:
                        formatted = _format_tool_for_openai(
                            tool, llm_api.custom_serializer
                        )
                    except Exception:  # noqa: BLE001 - one bad tool must not 500 the endpoint
                        _LOGGER.warning(
                            "Skipping tool %s: schema conversion failed",
                            getattr(tool, "name", "<unknown>"),
                            exc_info=True,
                        )
                        continue
                    if not is_json_serializable(formatted):
                        _LOGGER.warning(
                            "Skipping tool %s: converted schema is not JSON-serializable",
                            getattr(tool, "name", "<unknown>"),
                        )
                        continue
                    ha_tools.append(formatted)

            # Build response - always include tools
            response: dict[str, Any] = {
                "tools": ha_tools,
                "api_prompt": (
                    enrich_api_prompt(self._hass, llm_api.api_prompt)
                    if llm_api
                    else ""
                ),
            }

            # Security credentials (instance_id, instance_secret) are only
            # returned when the request bears the Supervisor token. Regular HA
            # users — even admins — must never see instance_secret, since
            # anyone holding it can forge voice-session signatures. The addon
            # authenticates with SUPERVISOR_TOKEN from its own environment.
            if _is_privileged(request):
                response["instance_id"] = self._instance_id
                response["instance_secret"] = self._instance_secret
                _LOGGER.debug(
                    "Tools endpoint (supervisor): returning %d tools with security credentials",
                    len(ha_tools),
                )
            else:
                _LOGGER.debug(
                    "Tools endpoint (non-supervisor): returning %d tools WITHOUT security credentials",
                    len(ha_tools),
                )

            return web.json_response(response)

        except Exception as e:
            _LOGGER.exception("Failed to get tools")
            return web.json_response({"error": str(e)}, status=500)


class HGAVoiceCredentialsView(HomeAssistantView):
    """Return per-session credentials to the add-on worker.

    Protected by SUPERVISOR_TOKEN so that credentials (the user's HA bearer)
    can only be retrieved by the Supervisor-managed add-on, never by HA users
    or external clients. The worker fetches this once per session after
    validating the LiveKit participant's instance signature.
    """

    url = "/api/hga/voice/session/{conversation_id}/credentials"
    name = "api:hga:voice:credentials"
    requires_auth = False  # manual SUPERVISOR_TOKEN validation below

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    @property
    def _runtime_data(self) -> HGAData:
        """Resolve the current runtime data live (survives entry reloads)."""
        return self._hass.data[DOMAIN]["runtime_data"]

    async def get(self, request: web.Request, conversation_id: str) -> web.Response:
        """Return the stored HA token for this conversation.

        Requires Authorization: Bearer {SUPERVISOR_TOKEN}.
        """
        if not _is_privileged(request):
            return web.json_response({"error": "forbidden"}, status=403)

        ha_token = self._runtime_data.get_ha_token(conversation_id)
        return web.json_response({"ha_token": ha_token})


class HGAToolCallbackView(HomeAssistantView):
    """Handle tool callback requests from the HGA Add-on.

    Gated on SUPERVISOR_TOKEN: the add-on always bears it, and no HA user or
    external client should be able to invoke tool execution against an
    arbitrary conversation_id. The user's HA token is looked up server-side
    rather than trusted from the request body.
    """

    url = "/api/hga/tool_callback/{conversation_id}"
    name = "api:hga:tool_callback"
    requires_auth = False  # manual SUPERVISOR_TOKEN validation below

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    @property
    def _runtime_data(self) -> HGAData:
        """Resolve the current runtime data live (survives entry reloads)."""
        return self._hass.data[DOMAIN]["runtime_data"]

    async def post(self, request: web.Request, conversation_id: str) -> web.Response:
        """Handle tool execution callback from add-on."""
        if not _is_privileged(request):
            _LOGGER.warning(
                "Tool callback rejected (non-supervisor) for conversation %s",
                conversation_id,
            )
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            data = await request.json()
            tool_name = data.get("tool_name")
            tool_args = data.get("tool_args", {})
            # ha_token is looked up server-side from the session store; never
            # trusted from the request body (the addon no longer sends it).
            ha_token = self._runtime_data.get_ha_token(conversation_id)

            _LOGGER.info(
                "=== TOOL CALLBACK ===\n"
                "  conversation_id: %s\n"
                "  tool_name: %s\n"
                "  tool_args: %s",
                conversation_id,
                tool_name,
                _redact_tool_args(tool_name, tool_args),
            )

            # Primitive dispatch — runs BEFORE the HA native tool execution.
            # Primitive names all start with "_" and use underscored identifiers.
            PRIMITIVES = {
                "_call_service": call_service,
                "_get_states": get_states,
                "_read_automations_file": read_automations_file_for_tool,
                "_write_and_reload_automations": write_and_reload_automations,
                "_delete_automation_entry": delete_automation_entry,
                "_upsert_automation": upsert_automation,
                "_set_sensor_state": set_sensor_state,
                "_query_history": query_history,
                "_get_camera_image": get_camera_image,
                "_broadcast_targets": broadcast_targets,
                "_broadcast_play": broadcast_play,
            }

            timer_reply = await _timer_tool(self._hass, tool_name, tool_args)
            if timer_reply is not None:
                return web.json_response(timer_reply)

            if tool_name == "_broadcast_play" and isinstance(tool_args, dict):
                # The device the person speaks to, from this turn's LLM context
                # (never from the request body).
                api = self._runtime_data.get_llm_api(conversation_id)
                tool_args = {
                    **{k: v for k, v in tool_args.items() if not k.startswith("_")},
                    "_source_device_id": getattr(
                        getattr(api, "llm_context", None), "device_id", None
                    ),
                }

            handler = PRIMITIVES.get(tool_name)
            if handler:
                try:
                    result = await handler(self._hass, tool_args, ha_token)
                    return web.json_response(result)
                except Exception as err:
                    _LOGGER.error("Primitive %s failed: %s", tool_name, err)
                    return web.json_response(
                        {"success": False, "error": f"Primitive failed: {err}"},
                        status=500,
                    )

            # Scene change notification (called by addon after direct Nexx API calls)
            if tool_name == "_notify_scene_change":
                reason = tool_args.get("reason", "updated")
                scene_id = tool_args.get("scene_id", "")
                name = tool_args.get("name", "")
                self._hass.states.async_set(
                    "sensor.nexx_scenes_updated",
                    datetime.now().isoformat(),
                    {"reason": reason, "scene_id": scene_id, "name": name},
                )
                _LOGGER.info("Updated sensor.nexx_scenes_updated (scene %s: %s)", reason, scene_id)
                return web.json_response({"success": True, "data": {"reason": reason, "scene_id": scene_id, "name": name}})

            # Note: update_automation is now handled as a hybrid tool in the add-on
            # (see nexx_conversation/core/graph.py _call_tools function)

            # Get the LLM API for this conversation (for HA-native tools)
            # If no llm_api exists (e.g., direct LiveKit connection via agents-playground),
            # create one on-demand
            llm_api = self._runtime_data.get_llm_api(conversation_id)
            if llm_api is None:
                _LOGGER.info(
                    "Creating on-demand LLM API for conversation %s", conversation_id
                )
                try:
                    llm_context = llm.LLMContext(
                        platform=DOMAIN,
                        context=None,
                        language=self._hass.config.language,
                        assistant=CONVERSATION_DOMAIN,
                        device_id=None,
                    )
                    llm_api = await llm.async_get_api(self._hass, "assist", llm_context)
                    # Register it for future calls in this conversation
                    self._runtime_data.register_llm_api(conversation_id, llm_api)
                except Exception as e:
                    _LOGGER.exception("Failed to create LLM API for conversation %s", conversation_id)
                    return web.json_response(
                        {"error": f"Failed to create LLM context: {e}"},
                        status=500,
                    )

            # Execute the tool using the LLM API's async_call_tool method
            # This matches how the original HGA implementation calls HA tools
            tool_input = llm.ToolInput(tool_name=tool_name, tool_args=tool_args)
            _LOGGER.info("  Calling llm_api.async_call_tool with: %s", tool_input)
            try:
                result = await llm_api.async_call_tool(tool_input)
                _LOGGER.info(
                    "=== TOOL RESULT ===\n"
                    "  tool_name: %s\n"
                    "  result: %s",
                    tool_name,
                    result,
                )
                return web.json_response(
                    {"success": True, "data": tool_result_to_json(result)}
                )
            except Exception as e:
                _LOGGER.exception(
                    "=== TOOL EXECUTION FAILED ===\n"
                    "  tool_name: %s\n"
                    "  error: %s",
                    tool_name,
                    e,
                )
                return web.json_response(
                    {"success": False, "error": f"Tool execution failed: {e}"},
                    status=500,
                )

        except Exception as e:
            _LOGGER.exception("Tool callback request failed: %s", e)
            return web.json_response({"error": str(e)}, status=500)


class HGAChatView(HomeAssistantView):
    """Direct chat endpoint that bypasses HA's conversation API.

    This endpoint provides the same flow as the voice session but for text:
    1. Register llm_api for tool callbacks
    2. Forward minimal request to add-on
    3. Return response

    The add-on fetches tools from /api/hga/tools and derives callback URL.
    """

    url = "/api/hga/chat"
    name = "api:hga:chat"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    @property
    def _runtime_data(self) -> HGAData:
        """Resolve the current runtime data live (survives entry reloads)."""
        return self._hass.data[DOMAIN]["runtime_data"]

    async def post(self, request: web.Request) -> web.Response:
        """Process a chat request.

        Request body:
        {
            "text": "Turn on the lights",
            "conversation_id": "optional-uuid",
            "context_metadata": {}
        }

        Response:
        {
            "response": "Done! I turned on the lights.",
            "conversation_id": "generated-or-provided-id"
        }
        """
        try:
            # Parse request
            try:
                data = await request.json()
            except Exception:
                return web.json_response(
                    {"error": "Invalid JSON body"},
                    status=400,
                )

            text = data.get("text", "").strip()
            messages = data.get("messages")
            if messages is not None and not isinstance(messages, list):
                return web.json_response(
                    {"error": "messages must be a list"},
                    status=400,
                )
            if not text and not messages:
                return web.json_response(
                    {"error": "text or messages is required"},
                    status=400,
                )

            # When the client sends full history, the last user turn is also
            # used as the text for native-intent matching. This keeps the
            # fast path working without forcing the client to also send text.
            if not text and messages:
                for msg in reversed(messages):
                    if msg.get("role") == "user" and msg.get("content"):
                        text = str(msg["content"]).strip()
                        break

            conversation_id = data.get("conversation_id") or str(uuid4())
            context_metadata = data.get("context_metadata", {})
            device_id = data.get("device_id")
            # The app's language (Profile). Only this one goes to the add-on:
            # without it the add-on uses "en" like voice. HA's own language is
            # just the fallback for the LLM context.
            app_language = body_language(data)
            language = app_language or self._hass.config.language

            # Always the authenticated HA user: a body user_id would let one
            # user read another user's memories.
            identity = identity_from_request(request)
            user_id, ha_token = identity.user_id, identity.ha_token

            _LOGGER.info(
                "Chat request: text=%s..., messages=%s, conversation_id=%s, has_token=%s, context_metadata=%s",
                text[:50] if len(text) > 50 else text,
                len(messages) if messages else 0,
                conversation_id,
                bool(ha_token),
                context_metadata,
            )

            # NATIVE INTENT PRE-PASS DISABLED — every request now routes through
            # the cloud LLM path (pure cloud route). To re-enable, uncomment.
            # native_response = await try_native_intent(
            #     hass=self._hass,
            #     text=text,
            #     context=request.get("hass_context"),
            #     language=language,
            #     device_id=device_id,
            # )
            # if native_response:
            #     if messages is None:
            #         self._runtime_data.store_native_exchange(
            #             conversation_id, text, native_response
            #         )
            #     return web.json_response({
            #         "response": native_response,
            #         "conversation_id": conversation_id,
            #     })

            # Register LLM API for tool callbacks
            # The add-on will call /api/hga/tool_callback/{conversation_id}
            llm_api = None
            try:
                llm_context = llm.LLMContext(
                    platform=DOMAIN,
                    context=identity.context,
                    language=language,
                    assistant=CONVERSATION_DOMAIN,
                    device_id=device_id,
                )
                llm_api = await llm.async_get_api(self._hass, "assist", llm_context)
                self._runtime_data.register_llm_api(conversation_id, llm_api)
                _LOGGER.debug("Registered LLM API for chat session %s", conversation_id)
            except Exception as e:
                _LOGGER.warning("Failed to register LLM API: %s", e)

            try:
                # Get tools from LLM API to push with the request
                if llm_api and llm_api.tools:
                    pushed_tools = [
                        _format_tool_for_openai(tool, llm_api.custom_serializer)
                        for tool in llm_api.tools
                        if not is_excluded_tool(tool.name)
                    ]
                    pushed_api_prompt = enrich_api_prompt(
                        self._hass, llm_api.api_prompt
                    )
                else:
                    pushed_tools = None
                    pushed_api_prompt = ""

                # Forward to add-on with pushed tools.
                # Skip prior_native_exchanges injection when the client sent
                # full history: the native turn is already in the client's
                # local state and will be part of `messages`.
                prior_exchanges = (
                    None
                    if messages is not None
                    else (
                        self._runtime_data.pop_native_exchanges(conversation_id)
                        or None
                    )
                )
                response_text = await self._runtime_data.addon_client.conversation(
                    text=text,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    context_metadata=context_metadata,
                    ha_token=ha_token,
                    ha_tools=pushed_tools,
                    ha_api_prompt=pushed_api_prompt,
                    prior_native_exchanges=prior_exchanges,
                    messages=messages,
                    language=app_language,
                )

                _LOGGER.info(
                    "Chat response: %d chars for conversation %s",
                    len(response_text) if response_text else 0,
                    conversation_id,
                )

                return web.json_response({
                    "response": response_text,
                    "conversation_id": conversation_id,
                })

            finally:
                # Release the LLM API a little after the reply: the add-on may
                # still run late tool calls for this turn (card #74).
                if llm_api:
                    self._hass.loop.call_later(
                        LLM_API_RELEASE_DELAY_SECONDS,
                        self._runtime_data.release_llm_api,
                        conversation_id,
                        llm_api,
                    )

        except Exception as e:
            _LOGGER.exception("Chat request failed")
            return web.json_response({"error": str(e)}, status=500)


_UPSERT_STATUS = {
    "conflict": 409,
    "not_found": 404,
    "invalid": 422,
    "write_failed": 500,
    "reload_failed": 500,
}


def _upsert_response(result: dict[str, Any], ok_status: int) -> web.Response:
    """Map an ``upsert_automation`` result to an HTTP response."""
    if result.get("success"):
        return web.json_response(result["data"], status=ok_status)
    code = result.get("code") or "write_failed"
    return web.json_response(
        {"error": result.get("error", "unknown error"), "code": code},
        status=_UPSERT_STATUS.get(code, 500),
    )


async def _read_automation_body(
    request: web.Request,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Return ``(body, automation)``, or None if the body is malformed."""
    try:
        body = await request.json()
    except Exception:
        return None
    automation = body.get("automation") if isinstance(body, dict) else None
    return (body, automation) if isinstance(automation, dict) else None


class HGAAutomationCollectionView(HomeAssistantView):
    """List automations (GET) and create one (POST)."""

    url = "/api/hga/automation"
    name = "api:hga:automation_collection"
    requires_auth = False  # gated by _is_privileged

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    async def get(self, request: web.Request) -> web.Response:
        """List all automations with their concurrency hash."""
        if not _is_privileged(request):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            automations = await read_automations_strict(self._hass)
            items = []
            for auto in automations:
                if not isinstance(auto, dict):
                    continue
                try:
                    digest = config_hash(auto)
                except TypeError:
                    # e.g. an unquoted `on:` key beside string keys
                    digest = None
                items.append({"config": auto, "hash": digest})
            # default=str like config_hash: hand-written YAML can hold real dates.
            # allow_nan=False: NaN would give a body no JSON parser accepts.
            text = json.dumps({"automations": items}, default=str, allow_nan=False)
        except Exception as e:
            _LOGGER.exception("Failed to list automations")
            return web.json_response({"error": str(e), "code": "read_failed"}, status=500)
        return web.json_response(text=text)

    async def post(self, request: web.Request) -> web.Response:
        """Create an automation with a server-generated id."""
        if not _is_privileged(request):
            return web.json_response({"error": "forbidden"}, status=403)
        parsed = await _read_automation_body(request)
        if parsed is None:
            return web.json_response(
                {"error": "body must contain an automation mapping", "code": "invalid"},
                status=422,
            )
        _, automation = parsed
        automation = {**automation, "id": uuid4().hex}
        try:
            result = await upsert_automation(self._hass, {"automation": automation})
        except Exception as e:
            _LOGGER.exception("Failed to create automation")
            return web.json_response({"error": str(e), "code": "write_failed"}, status=500)
        return _upsert_response(result, 201)


class HGAAutomationView(HomeAssistantView):
    """Endpoint to get or delete an automation by ID.

    GET: Returns automation config (alias, description, triggers, etc.)
    DELETE: Removes automation from automations.yaml (admin only)

    requires_auth is True: HA answers 401 to a request without a valid token, and
    counts it as a failed login. GET is open to any logged-in user (the app reads
    it with the person's own token); DELETE adds the admin gate.
    """

    url = "/api/hga/automation/{automation_id}"
    name = "api:hga:automation"
    requires_auth = True

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    async def get(self, request: web.Request, automation_id: str) -> web.Response:
        """Get automation config by ID."""
        if not automation_id:
            return web.json_response({"error": "automation_id is required"}, status=400)

        try:
            automations = await _read_automations_file(self._hass)
            for auto in automations:
                if auto.get("id") == automation_id:
                    # default=str like the list route: hand-written YAML can
                    # hold real dates, which json.dumps refuses.
                    return web.json_response(text=json.dumps(auto, default=str))
            return web.json_response({"error": "Automation not found"}, status=404)
        except Exception as e:
            _LOGGER.exception("Failed to get automation %s", automation_id)
            return web.json_response({"error": str(e)}, status=500)

    async def post(self, request: web.Request, automation_id: str) -> web.Response:
        """Replace an existing automation (optimistic concurrency via if_match)."""
        if not _is_privileged(request):
            return web.json_response({"error": "forbidden"}, status=403)
        parsed = await _read_automation_body(request)
        if parsed is None:
            return web.json_response(
                {"error": "body must contain an automation mapping", "code": "invalid"},
                status=422,
            )
        body, automation = parsed
        if_match = body.get("if_match")
        if if_match is not None and not isinstance(if_match, str):
            return web.json_response(
                {"error": "if_match must be a string", "code": "invalid"}, status=422
            )
        args: dict[str, Any] = {
            "automation": {**automation, "id": automation_id},
            "must_exist": True,
        }
        if if_match is not None:
            args["if_match"] = if_match
        try:
            result = await upsert_automation(self._hass, args)
        except Exception as e:
            _LOGGER.exception("Failed to update automation %s", automation_id)
            return web.json_response({"error": str(e), "code": "write_failed"}, status=500)
        return _upsert_response(result, 200)

    async def delete(self, request: web.Request, automation_id: str) -> web.Response:
        """Delete an automation by ID."""
        if not _is_privileged(request):
            return web.json_response({"error": "forbidden"}, status=403)
        if not automation_id:
            return web.json_response({"error": "automation_id is required"}, status=400)

        try:
            success = await _delete_automation_by_id(self._hass, automation_id)
            if success:
                _LOGGER.info("Deleted automation %s via API", automation_id)
                return web.json_response({
                    "success": True,
                    "message": f"Automation {automation_id} deleted",
                })
            else:
                return web.json_response({
                    "success": False,
                    "error": f"Automation {automation_id} not found",
                }, status=404)
        except Exception as e:
            _LOGGER.exception("Failed to delete automation %s", automation_id)
            return web.json_response({"error": str(e)}, status=500)


class HGATimerCleanupView(HomeAssistantView):
    """Endpoint to clean up orphaned HGA Timer automations.

    Finds [HGA Timer] automations whose associated timers are not running
    (idle, paused, or not found) and deletes them.

    This is useful when timers are cancelled externally (via HA UI)
    without going through the cancel_timed_action tool.
    """

    url = "/api/hga/timer_cleanup"
    name = "api:hga:timer_cleanup"
    requires_auth = True  # HA answers 401; the admin gate is in post()

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the view."""
        self._hass = hass

    async def post(self, request: web.Request) -> web.Response:
        """Clean up orphaned timer automations."""
        if not _is_privileged(request):
            return web.json_response({"error": "forbidden"}, status=403)
        try:
            result = await _cleanup_orphaned_timer_automations(self._hass)
            _LOGGER.info("Timer cleanup result: %s", result)
            return web.json_response(result)
        except Exception as e:
            _LOGGER.exception("Timer cleanup failed")
            return web.json_response({"error": str(e)}, status=500)


async def _llm_api_sweeper(runtime_data: HGAData, interval_seconds: float) -> None:
    """Periodically sweep stale llm_api registrations."""
    try:
        while True:
            await asyncio.sleep(interval_seconds)
            try:
                runtime_data.sweep_stale_llm_apis()
            except Exception:  # pragma: no cover - defensive
                _LOGGER.exception("llm_api sweeper iteration failed")
    except asyncio.CancelledError:
        pass


async def async_setup_entry(hass: HomeAssistant, entry: HGAConfigEntry) -> bool:
    """Set up Nexx Integration from a config entry."""
    # The version ends this line: the Nexx Bug Reporter add-on reads it from the core log.
    integration = await async_get_integration(hass, DOMAIN)
    _LOGGER.info("Setting up Nexx Integration %s", integration.version)

    # Get configuration - check both options (from Configure UI) and data (from initial setup)
    addon_url = entry.options.get(CONF_ADDON_URL) or entry.data.get(CONF_ADDON_URL, DEFAULT_ADDON_URL)

    # Get or generate security credentials for instance isolation
    # This ensures workers can only process requests from their own HA instance
    import secrets
    import uuid

    instance_id = entry.data.get(CONF_INSTANCE_ID)
    instance_secret = entry.data.get(CONF_INSTANCE_SECRET)

    # Generate missing credentials
    needs_update = False
    if not instance_id:
        instance_id = str(uuid.uuid4())
        needs_update = True
        _LOGGER.info("Generated new instance_id for security isolation: %s", instance_id[:8])
    else:
        _LOGGER.info("Using existing instance_id: %s", instance_id[:8])

    if not instance_secret:
        # Generate a cryptographically secure random secret (64 hex chars = 256 bits)
        instance_secret = secrets.token_hex(32)
        needs_update = True
        _LOGGER.info("Generated new instance_secret for HMAC signatures")
    else:
        _LOGGER.info("Using existing instance_secret")

    # Persist credentials if any were generated
    if needs_update:
        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_INSTANCE_ID: instance_id,
                CONF_INSTANCE_SECRET: instance_secret,
            },
        )

    # Create add-on client
    addon_client = AddonClient(addon_url)

    # HTTP views are registered on HA's PROCESS-GLOBAL aiohttp router and are
    # never torn down on unload, so re-registering them on a reload crashes
    # (aiohttp_cors: "already has OPTIONS handler") and aborts setup before the
    # platforms (incl. the conversation agent) are forwarded. So register each
    # view at most once per process, keyed by its unique `name`, and let the
    # views resolve their per-entry state (runtime data, proxy URL) live from
    # `hass.data[DOMAIN]` which every setup refreshes below.
    domain_data = hass.data.setdefault(DOMAIN, {})
    registered_views: set[str] = domain_data.setdefault("registered_views", set())

    def _register_once(view) -> None:
        if view.name in registered_views:
            return
        hass.http.register_view(view)
        registered_views.add(view.name)

    # Register tools endpoint FIRST (for add-on to fetch HA tools on-demand)
    # This must happen before the health check so LiveKit voice mode works
    # even if the HTTP add-on isn't reachable yet
    _register_once(HGAToolsView(hass, instance_id, instance_secret))
    _LOGGER.info("Registered tools endpoint at /api/hga/tools")

    # Tells the app whether the chat can answer (add-on has an LLM key).
    # Before the health check, which can take 120 s: until this exists the app
    # gets a 404 and takes this house for one with an old integration. Until
    # runtime_data is stored below, the view answers null.
    _register_once(HGACapabilitiesView(hass, DOMAIN))
    _LOGGER.info("Registered capabilities endpoint at /api/hga/capabilities")
    _register_once(HGAAppReportView())

    # Verify add-on is reachable (for HTTP conversation mode)
    addon_reachable = await addon_client.health_check()
    if not addon_reachable:
        _LOGGER.warning(
            "HGA Add-on is not reachable at %s - HTTP conversation mode disabled, "
            "but tools endpoint is still available for LiveKit voice mode",
            addon_url,
        )

    # Store runtime data (even if add-on not reachable, for tool callbacks)
    entry.runtime_data = HGAData(
        addon_client=addon_client,
        instance_id=instance_id,
        instance_secret=instance_secret,
    )
    # Publish the CURRENT runtime data for the once-registered views to read
    # live. A reload rebuilds runtime_data (and closes the old add-on client),
    # so views must never capture it directly.
    domain_data["runtime_data"] = entry.runtime_data

    # Register webhook for tool callbacks
    _register_once(HGAToolCallbackView(hass))
    _LOGGER.info("Registered tool callback webhook")

    # Register voice session credentials endpoint (SUPERVISOR_TOKEN gated).
    # The addon fetches the user's HA token from here so it never has to
    # travel inside a LiveKit JWT.
    _register_once(HGAVoiceCredentialsView(hass))
    _LOGGER.info("Registered voice session credentials endpoint")

    # Register chat endpoint (direct API - bypasses HA conversation API)
    _register_once(HGAChatView(hass))
    _LOGGER.info("Registered chat endpoint at /api/hga/chat")

    # Register the Nexx API reverse proxy. The app reaches the Nexx API add-on
    # only through here, over the single HA URL, so the -api subdomain is no
    # longer needed and the API port stays private. Publish the URL live so a
    # reconfigure+reload is picked up by the once-registered proxy view.
    nexx_api_url = (
        entry.options.get(CONF_NEXX_API_URL)
        or entry.data.get(CONF_NEXX_API_URL, DEFAULT_NEXX_API_URL)
    )
    domain_data["nexx_api_url"] = nexx_api_url
    _register_once(NexxApiProxyView(hass, nexx_api_url))
    _LOGGER.info("Registered Nexx API proxy -> %s", nexx_api_url)

    # Nexx Remote Access consent calls (admin only), forwarded to the add-on (card #37)
    _register_once(RemoteAccessView(hass))

    # Register timer cleanup endpoint
    _register_once(HGATimerCleanupView(hass))
    _LOGGER.info("Registered timer cleanup endpoint at /api/hga/timer_cleanup")

    # Register automation delete endpoint
    _register_once(HGAAutomationCollectionView(hass))
    _register_once(HGAAutomationView(hass))
    _LOGGER.info("Registered automation delete endpoint at /api/hga/automation/{id}")

    # Register voice session endpoint if LiveKit is configured
    # Check both options (from Configure UI) and data (from initial setup)
    livekit_url = entry.options.get(CONF_LIVEKIT_URL) or entry.data.get(CONF_LIVEKIT_URL)
    livekit_api_key = entry.options.get(CONF_LIVEKIT_API_KEY) or entry.data.get(CONF_LIVEKIT_API_KEY)
    livekit_api_secret = entry.options.get(CONF_LIVEKIT_API_SECRET) or entry.data.get(CONF_LIVEKIT_API_SECRET)

    _LOGGER.debug(
        "LiveKit config check: url=%s, key=%s, secret=%s",
        bool(livekit_url),
        bool(livekit_api_key),
        bool(livekit_api_secret),
    )

    if livekit_url and livekit_api_key and livekit_api_secret:
        _register_once(
            HGAVoiceSessionView(
                hass,
                livekit_url,
                livekit_api_key,
                livekit_api_secret,
                instance_id,
                instance_secret,
            )
        )
        _LOGGER.info("Registered voice session endpoint (LiveKit enabled)")
    else:
        _LOGGER.info(
            "Voice session endpoint not registered (LiveKit not configured). "
            "Set livekit_url, livekit_api_key, and livekit_api_secret to enable."
        )

    # Register cleanup event listener for timer automations (legacy pool timers).
    # async_reload_entry calls unload/setup directly (entry.async_on_unload
    # callbacks don't run there), so the previous setup's listener is dropped here.
    if (unsub := domain_data.pop("automation_cleanup_unsub", None)) is not None:
        unsub()
    domain_data["automation_cleanup_unsub"] = hass.bus.async_listen(
        "hga_automation_cleanup", _create_automation_cleanup_handler(hass)
    )
    _LOGGER.info("Registered automation cleanup event listener")

    # Timers owned by the integration (card #77, timer contract v1).
    await _async_setup_timers(hass, entry, domain_data)

    # Start background sweeper for stale llm_api registrations.
    # Voice sessions register an llm_api on session creation but the
    # integration never receives an "end" signal, so the TTL sweeper keeps
    # _llm_apis from growing unbounded across reboots and crashed sessions.
    sweep_interval = 5 * 60  # every 5 minutes
    sweep_task = hass.async_create_background_task(
        _llm_api_sweeper(entry.runtime_data, sweep_interval),
        name="hga_llm_api_sweeper",
    )
    # Wrap the cancel in a callback that returns None. Task.cancel() returns a
    # bool, and HA schedules any non-None on-unload return value as a task —
    # on HA 2025.12+ that raises "a coroutine was expected, got True".
    @callback
    def _cancel_sweeper() -> None:
        sweep_task.cancel()

    entry.async_on_unload(_cancel_sweeper)
    _LOGGER.info("Started llm_api sweeper (interval=%ds)", sweep_interval)

    # Reload the entry when options change (e.g. the add-on URL is edited in the
    # Configure dialog) so the AddonClient is rebuilt with the new value.
    # Without this, saved option changes never take effect until a manual reload
    # or HA restart.
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))

    # Initialize notification sensors for Flutter app (non-admin users can subscribe to state_changed)
    hass.states.async_set("sensor.nexx_automations_updated", "initialized", {"reason": "startup"})
    hass.states.async_set("sensor.nexx_scenes_updated", "initialized", {"reason": "startup"})
    _LOGGER.info("Initialized sensor.nexx_automations_updated and sensor.nexx_scenes_updated")

    # Mirror HA's "conversation" Assist exposure to the EXPOSE_LABEL label.
    setup_label_exposure(hass, entry)

    # Broadcast targets (card #87): the label installers add to sound devices.
    async_ensure_broadcast_label(hass)

    # nexx_integration.send_notification: push to the Nexx app (via Nexx API -> relay).
    setup_notify_action(hass, entry)

    # Customer onboarding (card #55): invitations + /api/nexx/onboarding/*.
    # Isolated: a failure here must never take chat/voice down.
    try:
        await setup_onboarding(hass, entry, _register_once)
    except Exception:  # pragma: no cover - defensive
        _LOGGER.exception("Customer onboarding could not be set up")

    # Set up platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _LOGGER.info("Nexx Integration setup complete")
    return True


async def _async_setup_timers(
    hass: HomeAssistant, entry: HGAConfigEntry, domain_data: dict[str, Any]
) -> None:
    """Start the timer manager and clean old pool-timer automations once."""
    from homeassistant.helpers.start import async_at_started

    from .core.timer_entities import TimerEntities
    from .core.timer_service import TimerManager
    from .core.timer_store import TimerStore

    # One manager per process: async_reload_entry calls unload/setup directly
    # and skips entry.async_on_unload callbacks, so stop the previous one here.
    if (previous := domain_data.pop("timers", None)) is not None:
        previous.async_stop()
    if (unsub := domain_data.pop("timers_at_started_unsub", None)) is not None:
        unsub()

    manager = TimerManager(
        hass,
        TimerStore(hass),
        TimerEntities(hass),
        # Same moment async_at_started fires: devices are loaded by then.
        is_started=lambda: hass.state is CoreState.running,
    )
    try:
        await manager.async_start()
    except Exception:
        _LOGGER.exception("Timers could not start; timer tools answer timer_unavailable")
        manager.async_stop()
        return
    domain_data["timers"] = manager

    @callback
    def _stop_timers() -> None:
        manager.async_stop()
        if domain_data.get("timers") is manager:
            domain_data.pop("timers")

    entry.async_on_unload(_stop_timers)

    async def _at_started(_hass: HomeAssistant) -> None:
        # Timers that ended while HA was down, now that devices are loaded.
        try:
            await manager.async_run_pending()
        except Exception:
            _LOGGER.exception("Running timers that ended during the restart failed")
        # Old pool-timer automations (automations are loaded by now).
        try:
            result = await _cleanup_orphaned_timer_automations(hass)
            _LOGGER.info("Start-up timer cleanup: %s", result["message"])
        except Exception:
            _LOGGER.exception("Start-up timer cleanup failed")

    # Once HA has started; right away on an entry reload.
    domain_data["timers_at_started_unsub"] = async_at_started(hass, _at_started)


async def async_unload_entry(hass: HomeAssistant, entry: HGAConfigEntry) -> bool:
    """Unload a config entry."""
    _LOGGER.info("Unloading Nexx Integration")

    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)

    # Close add-on client
    if entry.runtime_data:
        await entry.runtime_data.addon_client.close()

    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload config entry."""
    await async_unload_entry(hass, entry)
    await async_setup_entry(hass, entry)
