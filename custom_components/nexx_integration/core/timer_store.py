"""Stored timer records (``.storage/nexx_integration.timers``), saved on every change."""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

STORAGE_KEY = "nexx_integration.timers"
STORAGE_VERSION = 1


class TimerStore:
    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.records: dict[str, dict[str, Any]] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self.records = {
            record["id"]: record
            for record in data.get("timers", [])
            if isinstance(record, dict) and isinstance(record.get("id"), str)
        }

    async def async_save(self) -> None:
        await self._store.async_save({"timers": list(self.records.values())})
