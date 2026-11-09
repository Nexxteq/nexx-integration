"""HTTP client for communicating with the HGA Add-on."""

from __future__ import annotations

import base64
import logging
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)


def body_language(body: dict[str, Any]) -> str:
    """The language the app sent in a chat body, or "" if none or not text."""
    value = body.get("language")
    return value.strip() if isinstance(value, str) else ""


class AddonClient:
    """HTTP client for the HGA Add-on API."""

    def __init__(self, base_url: str, timeout: float = 120.0) -> None:
        """Initialize the client."""
        self._base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout)
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        """Get or create the HTTP session."""
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self._session

    async def close(self) -> None:
        """Close the HTTP session."""
        if self._session and not self._session.closed:
            await self._session.close()
            self._session = None

    async def health_check(self) -> bool:
        """Check if the add-on is healthy."""
        try:
            session = await self._get_session()
            async with session.get(f"{self._base_url}/api/health") as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return data.get("status") == "ok"
        except Exception as e:
            _LOGGER.warning("Add-on health check failed: %s", e)
        return False

    async def chat_available(self) -> bool | None:
        """Whether the add-on can answer chat messages; None if unknown.

        Uses /api/health's chat_available, or models_initialized for an older
        add-on that doesn't send it. Only real booleans count. Short timeout
        of its own: the client's default is 120 s and the app is waiting on
        this.
        """
        try:
            session = await self._get_session()
            async with session.get(
                f"{self._base_url}/api/health",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
            if not isinstance(data, dict):
                return None
            key = "chat_available" if "chat_available" in data else "models_initialized"
            if isinstance(data.get(key), bool):
                return data[key]
        except Exception as e:
            _LOGGER.warning("Add-on chat availability check failed: %s", e)
        return None

    async def conversation(
        self,
        text: str,
        conversation_id: str,
        user_id: str,
        context_metadata: dict[str, Any] | None = None,
        ha_token: str = "",
        ha_tools: list[dict[str, Any]] | None = None,
        ha_api_prompt: str = "",
        prior_native_exchanges: list[dict[str, str]] | None = None,
        messages: list[dict[str, str]] | None = None,
        language: str | None = None,
    ) -> str:
        """
        Send a conversation request to the add-on.

        Tools and api_prompt are pushed in the request payload to eliminate
        the round-trip latency of the add-on pulling them. If not provided,
        the add-on falls back to fetching from /api/hga/tools.

        Args:
            text: User message text (legacy single-turn field; addon ignores
                it when ``messages`` is provided).
            conversation_id: Unique conversation ID.
            user_id: User identifier.
            context_metadata: Optional context (e.g., automation_id being discussed).
            ha_token: User's HA authentication token for downstream API calls.
            ha_tools: Formatted HA tool schemas to push to add-on.
            ha_api_prompt: HA api_prompt (entity context) to push to add-on.
            prior_native_exchanges: Optional list of buffered native intent exchanges to inject into message history.
            messages: Optional full conversation history as a list of
                ``{"role": ..., "content": ...}`` entries. When provided, the
                addon uses it directly and ignores ``text`` / the compat shim.
            language: User's language (e.g. "en", "pt"). The add-on asks HA's
                intent engine in this language; without it, "en". Anything
                that is not text is left out (the add-on would reject it).

        Returns:
            The AI response text.
        """
        session = await self._get_session()
        payload = {
            "text": text,
            "conversation_id": conversation_id,
            "user_id": user_id,
            "context_metadata": context_metadata or {},
        }
        if messages is not None:
            payload["messages"] = messages
        if ha_token:
            payload["ha_token"] = ha_token
        if ha_tools is not None:
            payload["tools"] = ha_tools
            payload["api_prompt"] = ha_api_prompt
        if prior_native_exchanges:
            payload["prior_native_exchanges"] = prior_native_exchanges
        if language and isinstance(language, str):
            payload["language"] = language

        try:
            async with session.post(
                f"{self._base_url}/api/conversation",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("response", "")
        except aiohttp.ClientError as e:
            _LOGGER.exception("Conversation request failed")
            raise RuntimeError(f"Add-on request failed: {e}") from e

    async def analyze_image(
        self,
        image_bytes: bytes,
        camera_name: str,
        detection_keywords: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Send an image for analysis.

        Args:
            image_bytes: Raw image bytes.
            camera_name: Name of the camera.
            detection_keywords: Optional keywords to focus on.

        Returns:
            Analysis result with summary and detected people.
        """
        session = await self._get_session()
        payload = {
            "image_base64": base64.b64encode(image_bytes).decode("utf-8"),
            "camera_name": camera_name,
            "detection_keywords": detection_keywords,
        }

        try:
            async with session.post(
                f"{self._base_url}/api/analyze_image",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                return await resp.json()
        except aiohttp.ClientError as e:
            _LOGGER.exception("Image analysis request failed")
            raise RuntimeError(f"Add-on request failed: {e}") from e

    async def upsert_memory(
        self,
        content: str,
        context: str = "",
        memory_id: str = "",
        user_id: str = "default_user",
    ) -> str:
        """
        Store or update a memory.

        Args:
            content: Memory content.
            context: Additional context.
            memory_id: Optional ID for updates.
            user_id: User identifier for memory namespace.

        Returns:
            Result message.
        """
        session = await self._get_session()
        payload = {
            "content": content,
            "context": context,
            "memory_id": memory_id,
            "user_id": user_id,
        }

        try:
            async with session.post(
                f"{self._base_url}/api/upsert_memory",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("result", "")
        except aiohttp.ClientError as e:
            _LOGGER.exception("Memory upsert request failed")
            raise RuntimeError(f"Add-on request failed: {e}") from e

