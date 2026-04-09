"""Runtime data structures for Nexx Integration (Slim Integration)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.helpers import llm

    from .addon_client import AddonClient


@dataclass
class HGAData:
    """Runtime data for the integration."""

    addon_client: AddonClient
    # Security isolation credentials
    instance_id: str = ""  # Unique instance ID
    instance_secret: str = ""  # Shared secret for HMAC signatures
    # Store LLM APIs by conversation_id for tool callbacks
    _llm_apis: dict[str, llm.APIInstance] = field(default_factory=dict)
    # Buffer for native intent exchanges (pushed to addon with next LLM request)
    _native_exchanges: dict[str, list[dict[str, str]]] = field(default_factory=dict)

    def register_llm_api(self, conversation_id: str, llm_api: llm.APIInstance) -> None:
        """Register an LLM API for a conversation (for tool callbacks)."""
        self._llm_apis[conversation_id] = llm_api

    def unregister_llm_api(self, conversation_id: str) -> None:
        """Unregister an LLM API after conversation completes."""
        self._llm_apis.pop(conversation_id, None)

    def get_llm_api(self, conversation_id: str) -> llm.APIInstance | None:
        """Get the LLM API for a conversation."""
        return self._llm_apis.get(conversation_id)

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
