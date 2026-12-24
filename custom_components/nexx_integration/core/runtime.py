"""Runtime data structures for Nexx Integration (Slim Integration)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers import llm

    from .addon_client import AddonClient

_LOGGER = logging.getLogger(__name__)

# LLM API registrations older than this are swept by the background task.
# Voice sessions are long-lived but rarely exceed 30 minutes. Anything older
# is almost certainly a leaked registration from a crashed or abandoned
# voice session (voice is the only path that registers without a matching
# unregister — text paths clean up in their finally blocks).
LLM_API_TTL_SECONDS = 30 * 60

# Text turns keep their llm_api this long after the reply (card #74): the add-on
# may answer "Done." at once and finish the model's second call in the
# background (SKIP_SECOND_CALL, capped at 30 s there); tools that call asks for
# come back through the tool callback and need the registration.
LLM_API_RELEASE_DELAY_SECONDS = 60


@dataclass
class HGAData:
    """Runtime data for the integration."""

    addon_client: AddonClient
    # Security isolation credentials
    instance_id: str = ""  # Unique instance ID
    instance_secret: str = ""  # Shared secret for HMAC signatures
    # Store LLM APIs by conversation_id for tool callbacks
    _llm_apis: dict[str, llm.APIInstance] = field(default_factory=dict)
    # Track when each llm_api was registered so stale voice-session entries
    # can be swept. Text paths still unregister explicitly in finally blocks
    # and are unaffected by the TTL.
    _llm_api_registered_at: dict[str, float] = field(default_factory=dict)
    # Server-side storage for per-session HA tokens. Keeps the user's HA
    # bearer token out of LiveKit JWT metadata (which is signed but not
    # encrypted). The worker fetches this over the authenticated credentials
    # endpoint using its SUPERVISOR_TOKEN.
    _ha_tokens: dict[str, str] = field(default_factory=dict)
    _ha_token_registered_at: dict[str, float] = field(default_factory=dict)
    # Buffer for native intent exchanges (pushed to addon with next LLM request)
    _native_exchanges: dict[str, list[dict[str, str]]] = field(default_factory=dict)

    def register_llm_api(self, conversation_id: str, llm_api: llm.APIInstance) -> None:
        """Register an LLM API for a conversation (for tool callbacks)."""
        self._llm_apis[conversation_id] = llm_api
        self._llm_api_registered_at[conversation_id] = time.monotonic()

    def unregister_llm_api(self, conversation_id: str) -> None:
        """Unregister an LLM API after conversation completes."""
        self._llm_apis.pop(conversation_id, None)
        self._llm_api_registered_at.pop(conversation_id, None)

    def release_llm_api(self, conversation_id: str, llm_api: llm.APIInstance) -> None:
        """Unregister a turn's llm_api, unless a newer turn registered another one.

        Follow-up turns reuse the conversation id, so a delayed release of an
        older turn must leave the newer turn's registration alone.
        """
        if self._llm_apis.get(conversation_id) is llm_api:
            self.unregister_llm_api(conversation_id)

    def get_llm_api(self, conversation_id: str) -> llm.APIInstance | None:
        """Get the LLM API for a conversation."""
        return self._llm_apis.get(conversation_id)

    def sweep_stale_llm_apis(self, ttl_seconds: float = LLM_API_TTL_SECONDS) -> int:
        """Remove llm_api registrations older than ttl_seconds.

        Returns the number of entries removed. Voice sessions register an
        llm_api on session creation but the integration never receives an
        "end" signal — the TTL is what keeps the dict bounded.
        """
        cutoff = time.monotonic() - ttl_seconds
        stale = [
            cid
            for cid, registered_at in self._llm_api_registered_at.items()
            if registered_at < cutoff
        ]
        for cid in stale:
            self._llm_apis.pop(cid, None)
            self._llm_api_registered_at.pop(cid, None)
        if stale:
            _LOGGER.info(
                "Swept %d stale llm_api registrations (ttl=%ds)",
                len(stale),
                int(ttl_seconds),
            )
        # Also sweep stale ha_tokens on the same cadence — they share a
        # lifecycle with voice sessions.
        stale_tokens = [
            cid
            for cid, registered_at in self._ha_token_registered_at.items()
            if registered_at < cutoff
        ]
        for cid in stale_tokens:
            self._ha_tokens.pop(cid, None)
            self._ha_token_registered_at.pop(cid, None)
        if stale_tokens:
            _LOGGER.info(
                "Swept %d stale ha_token entries (ttl=%ds)",
                len(stale_tokens),
                int(ttl_seconds),
            )
        return len(stale)

    def store_ha_token(self, conversation_id: str, ha_token: str) -> None:
        """Store the user's HA token for a voice session.

        The token is fetched by the addon worker over the authenticated
        credentials endpoint; it never ships in LiveKit JWT metadata.
        """
        if not ha_token:
            return
        self._ha_tokens[conversation_id] = ha_token
        self._ha_token_registered_at[conversation_id] = time.monotonic()

    def get_ha_token(self, conversation_id: str) -> str:
        """Get the stored HA token for a conversation (empty if none)."""
        return self._ha_tokens.get(conversation_id, "")

    def forget_ha_token(self, conversation_id: str) -> None:
        """Remove the stored HA token for a conversation."""
        self._ha_tokens.pop(conversation_id, None)
        self._ha_token_registered_at.pop(conversation_id, None)

    def store_native_exchange(
        self, conversation_id: str, user_text: str, response_text: str
    ) -> None:
        """Store a native intent exchange for later injection into LLM context."""
        if conversation_id not in self._native_exchanges:
            self._native_exchanges[conversation_id] = []
        self._native_exchanges[conversation_id].append(
            {"user": user_text, "assistant": response_text}
        )

    def pop_native_exchanges(
        self, conversation_id: str
    ) -> list[dict[str, str]]:
        """Pop buffered native exchanges for a conversation (clears the buffer)."""
        return self._native_exchanges.pop(conversation_id, [])


type HGAConfigEntry = ConfigEntry[HGAData]
