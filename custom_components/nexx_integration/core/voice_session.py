"""LiveKit voice session management for Nexx Integration.

This module provides endpoints for creating LiveKit voice sessions.
The token contains minimal metadata with cryptographic signature for security.
The add-on fetches tools on-demand via /api/hga/tools and derives callback URLs.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from aiohttp import web
from livekit import api

from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.http import HomeAssistantView
from homeassistant.helpers import llm

from ..const import DOMAIN

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

    from .runtime import HGAData

_LOGGER = logging.getLogger(__name__)


# Number of seconds a voice session token remains valid for worker validation.
# The worker compares server-provided `exp` against its own clock at join time,
# so the window only needs to cover the mobile->LK->worker handshake.
SESSION_EXP_WINDOW_SECONDS = 300


def _compute_instance_signature(
    instance_id: str,
    conversation_id: str,
    room_name: str,
    exp: int,
    secret: str,
) -> str:
    """Compute HMAC-SHA256 signature for voice-session validation.

    Binds the signature to (instance_id, conversation_id, room_name, exp) so a
    leaked signature cannot be replayed in a different room or after the
    expiry window. The secret stays server-side in both HA (integration) and
    the addon (fetched at prewarm via SUPERVISOR_TOKEN).

    Returns:
        Hex-encoded HMAC-SHA256 signature
    """
    message = f"{instance_id}:{conversation_id}:{room_name}:{exp}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _shown_by_app(capabilities: Any) -> dict[str, list[str]] | None:
    """The widgets the app declares, e.g. ``{"widgets": ["chart"]}``, or None.

    Only a few short names are kept: the token travels in a URL.
    """
    widgets = capabilities.get("widgets") if isinstance(capabilities, dict) else None
    if not isinstance(widgets, list):
        return None
    names = [w for w in widgets[:10] if isinstance(w, str) and len(w) <= 32]
    return {"widgets": names} if names else None


class HGAVoiceSessionView(HomeAssistantView):
    """Handle LiveKit voice session creation requests.

    This endpoint creates a LiveKit token with:
    - thread_id: Conversation identifier
    - user_id: User identifier
    - instance_id: HA instance identifier for security isolation
    - instance_sig: HMAC signature proving this token was created by this HA

    The add-on fetches tools on-demand via /api/hga/tools and derives
    the callback URL from its configuration. This keeps sensitive data
    (tools, entity lists) server-side and out of the client token.

    Security: The instance_sig is a cryptographic signature that proves
    the token was created by this HA instance. Even if an attacker knows
    the instance_id, they cannot forge valid tokens without the secret.
    """

    url = "/api/hga/voice/session"
    name = "api:hga:voice:session"
    requires_auth = True  # Requires HA authentication

    def __init__(
        self,
        hass: HomeAssistant,
        livekit_url: str,
        livekit_api_key: str,
        livekit_api_secret: str,
        instance_id: str,
        instance_secret: str,
    ) -> None:
        """Initialize the view.

        ``runtime_data`` is resolved live from ``hass.data`` so that a config
        entry reload (which rebuilds it) does not leave this once-registered
        view holding a stale, closed add-on client. LiveKit credentials and the
        instance id/secret are captured here; changing those via Reconfigure
        takes effect on the next full HA restart.
        """
        self._hass = hass
        self._livekit_url = livekit_url
        self._livekit_api_key = livekit_api_key
        self._livekit_api_secret = livekit_api_secret
        self._instance_id = instance_id
        self._instance_secret = instance_secret

    @property
    def _runtime_data(self) -> HGAData:
        """Resolve the current runtime data live (survives entry reloads)."""
        return self._hass.data[DOMAIN]["runtime_data"]

    async def post(self, request: web.Request) -> web.Response:
        """Create a new voice session and return LiveKit connection details.

        Request body (optional):
        {
            "conversation_id": "existing-thread-id",  // Optional, generated if not provided
            "device_id": "device-abc",                // Optional, for device context
            "language": "en",                         // Optional, defaults to HA default
            "client_capabilities": {"widgets": ["chart"]}  // Optional, what the app can show
        }

        Response:
        {
            "livekit_url": "wss://...",
            "token": "eyJ...",
            "room_name": "hga-session-abc",
            "conversation_id": "thread-xyz"
        }
        """
        try:
            # Parse request
            try:
                data = await request.json()
            except Exception:
                data = {}

            conversation_id = data.get("conversation_id") or str(uuid4())
            device_id = data.get("device_id")
            language = data.get("language") or self._hass.config.language
            context_metadata = data.get("context_metadata", {})

            # Get user from request
            user = request.get("hass_user")
            user_id = user.id if user else "default_user"

            # Extract HA token from Authorization header for downstream API calls (e.g., Nexx API).
            # The token is stored server-side keyed by conversation_id and fetched by the
            # worker via /api/hga/voice/session/{id}/credentials using SUPERVISOR_TOKEN.
            # It is NOT embedded in LiveKit JWT metadata — JWTs are signed but not encrypted.
            ha_token = ""
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                ha_token = auth_header[7:]  # Remove "Bearer " prefix
            if ha_token:
                self._runtime_data.store_ha_token(conversation_id, ha_token)

            # Register LLM API for tool callbacks
            # The add-on will call /api/hga/tool_callback/{conversation_id}
            # and we need the llm_api to execute HA-native tools
            try:
                llm_context = llm.LLMContext(
                    platform=DOMAIN,
                    context=request.get("hass_context"),
                    language=language,
                    assistant=CONVERSATION_DOMAIN,
                    device_id=device_id,
                )
                llm_api = await llm.async_get_api(self._hass, "assist", llm_context)
                self._runtime_data.register_llm_api(conversation_id, llm_api)
                _LOGGER.debug("Registered LLM API for voice session %s", conversation_id)
            except Exception as e:
                _LOGGER.warning("Failed to register LLM API: %s", e)

            # Create room name - include a random suffix so each call (including
            # retries after a failed first attempt) lands in a unique room.
            # Without this, retrying with the same conversation_id would reuse
            # the old room which may still have a stale agent worker, causing
            # two workers to subscribe to the user's audio and produce doubled
            # transcriptions and responses.
            # The LangGraph conversation thread persists via conversation_id,
            # independent of the LiveKit room name.
            room_name = f"hga-{conversation_id[:8]}-{uuid4().hex[:6]}"

            # Compute cryptographic signature for security validation.
            # Bound to (instance_id, conversation_id, room_name, exp) so a
            # leaked sig cannot be replayed in another room or after expiry.
            exp = int(time.time()) + SESSION_EXP_WINDOW_SECONDS
            instance_sig = _compute_instance_signature(
                self._instance_id,
                conversation_id,
                room_name,
                exp,
                self._instance_secret,
            )

            # Build metadata for token. Deliberately excludes ha_token — the
            # worker fetches it server-side via the credentials endpoint.
            # Anyone who captures the JWT sees only public identifiers +
            # a signature over them; no reusable secrets.
            token_metadata = {
                "thread_id": conversation_id,
                "user_id": user_id,
                "instance_id": self._instance_id,
                "instance_sig": instance_sig,
                "room_name": room_name,
                "exp": exp,
            }

            # Include context_metadata if provided (serialized as JSON string for LiveKit)
            if context_metadata:
                token_metadata["context_metadata"] = json.dumps(context_metadata)

            capabilities = _shown_by_app(data.get("client_capabilities"))
            if capabilities:
                token_metadata["client_capabilities"] = capabilities

            # Generate LiveKit token
            token = (
                api.AccessToken(self._livekit_api_key, self._livekit_api_secret)
                .with_identity(f"user-{user_id[:8]}")
                .with_name(f"User {user_id[:8]}")
                .with_metadata(json.dumps(token_metadata))
                .with_grants(
                    api.VideoGrants(
                        room_join=True,
                        room=room_name,
                        can_publish=True,
                        can_subscribe=True,
                    )
                )
                .to_jwt()
            )

            # Create room with the dispatch bundled in.
            #
            # Using CreateRoomRequest.agents to declare the agent at room
            # creation time (instead of a separate create_dispatch call)
            # prevents LiveKit's auto-dispatch from firing on this room.
            # With multiple HA instances sharing one LiveKit project,
            # auto-dispatch on create_room would fan the room out to any
            # worker still registered with an empty agent_name — i.e.
            # tenants on the old code — which would then reject the
            # signature and publish auth_failed on the data channel.
            # By pre-declaring the named agent, LK routes to it directly
            # and skips the empty-name pool entirely. Each HA's voice
            # sessions are isolated the moment it deploys this change,
            # independent of when other HAs upgrade.
            try:
                lk_api = api.LiveKitAPI(
                    self._livekit_url.replace("wss://", "https://"),
                    self._livekit_api_key,
                    self._livekit_api_secret,
                )
                try:
                    await lk_api.room.create_room(
                        api.CreateRoomRequest(
                            name=room_name,
                            agents=[
                                api.RoomAgentDispatch(
                                    agent_name=f"nexx-{self._instance_id}",
                                ),
                            ],
                        )
                    )
                finally:
                    await lk_api.aclose()
            except Exception as dispatch_err:
                _LOGGER.error(
                    "Room/agent dispatch failed for conversation %s: %s",
                    conversation_id,
                    dispatch_err,
                )
                self._runtime_data.unregister_llm_api(conversation_id)
                self._runtime_data.forget_ha_token(conversation_id)
                return web.json_response(
                    {"error": f"Failed to dispatch voice agent: {dispatch_err}"},
                    status=503,
                )

            _LOGGER.info(
                "Created voice session: conversation_id=%s, room=%s, instance_id=%s",
                conversation_id,
                room_name,
                self._instance_id[:8],
            )

            return web.json_response(
                {
                    "livekit_url": self._livekit_url,
                    "token": token,
                    "room_name": room_name,
                    "conversation_id": conversation_id,
                }
            )

        except Exception as e:
            _LOGGER.exception("Failed to create voice session")
            # Best-effort cleanup in case registration happened before the error
            try:
                self._runtime_data.unregister_llm_api(conversation_id)
                self._runtime_data.forget_ha_token(conversation_id)
            except Exception:
                pass
            return web.json_response({"error": str(e)}, status=500)
