"""HTTP client for communicating with the HGA Add-on."""

from __future__ import annotations

import base64
import logging
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)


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

    async def conversation(
        self,
        text: str,
        conversation_id: str,
        user_id: str,
        context_metadata: dict[str, Any] | None = None,
        ha_token: str = "",
        ha_tools: list[dict[str, Any]] | None = None,
        ha_api_prompt: str = "",
    ) -> str:
        """
        Send a conversation request to the add-on.

        Tools and api_prompt are pushed in the request payload to eliminate
        the round-trip latency of the add-on pulling them. If not provided,
        the add-on falls back to fetching from /api/hga/tools.

        Args:
            text: User message text.
            conversation_id: Unique conversation ID.
            user_id: User identifier.
            context_metadata: Optional context (e.g., automation_id being discussed).
            ha_token: User's HA authentication token for downstream API calls.
            ha_tools: Formatted HA tool schemas to push to add-on.
            ha_api_prompt: HA api_prompt (entity context) to push to add-on.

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
        if ha_token:
            payload["ha_token"] = ha_token
        if ha_tools is not None:
            payload["tools"] = ha_tools
            payload["api_prompt"] = ha_api_prompt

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

    async def search_automations(
        self,
        automations: list[dict[str, Any]],
        query: str,
    ) -> list[str]:
        """
        Search automations using LLM-powered semantic matching.

        Args:
            automations: List of automation dicts.
            query: Natural language search query.

        Returns:
            List of matching automation IDs.
        """
        session = await self._get_session()
        payload = {
            "automations": automations,
            "query": query,
        }

        try:
            async with session.post(
                f"{self._base_url}/api/llm/search_automations",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                return data.get("matching_ids", [])
        except aiohttp.ClientError as e:
            _LOGGER.exception("Automation search request failed")
            raise RuntimeError(f"Add-on request failed: {e}") from e

    async def modify_automation(
        self,
        current_yaml: str,
        modification_request: str,
    ) -> str:
        """
        Modify automation YAML using LLM.

        Args:
            current_yaml: The current automation YAML string.
            modification_request: Natural language description of changes.

        Returns:
            Modified YAML string.
        """
        session = await self._get_session()
        payload = {
            "current_yaml": current_yaml,
            "modification_request": modification_request,
        }

        try:
            async with session.post(
                f"{self._base_url}/api/llm/modify_automation",
                json=payload,
            ) as resp:
                resp.raise_for_status()
                data = await resp.json()
                if data.get("error"):
                    _LOGGER.warning("Automation modification error: %s", data["error"])
                    return ""
                return data.get("new_yaml", "")
        except aiohttp.ClientError as e:
            _LOGGER.exception("Automation modification request failed")
            raise RuntimeError(f"Add-on request failed: {e}") from e
