"""The only HA-internal code for timers (card #77, design A).

HA 2026.12 has no public way for an integration to create timer helpers, so
the integration adds its own ``Timer`` entities to HA's timer component
(``hass.data[DATA_TIMER].component``). They are real ``timer.*`` entities: HA's
timer services, events, restore and the app's websocket all work on them.
If the timer component or these internals are missing, ``available()`` is
False and the timer primitives answer ``timer_unavailable``.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.core import HomeAssistant

from . import timer_contract as tc

_LOGGER = logging.getLogger(__name__)

try:
    from homeassistant.components.timer import Timer
    from homeassistant.components.timer.const import DATA_TIMER
except ImportError:  # pragma: no cover - HA changed its timer internals
    Timer = None
    DATA_TIMER = None


def _hms(seconds: int) -> str:
    hours, rest = divmod(int(seconds), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}"


if Timer is not None:

    class NexxTimer(Timer):
        """A timer entity carrying the contract attributes.

        No unique_id: nothing lands in the entity registry, so a removed timer
        leaves nothing behind. Restore works by entity id.
        """

        nexx_attributes: dict[str, Any]

        @property
        def unique_id(self) -> str | None:
            return None

        @property
        def extra_state_attributes(self) -> dict[str, Any]:
            return {**super().extra_state_attributes, **self.nexx_attributes}


class TimerEntities:
    """Add, drive and remove ``timer.hga_<id>`` entities."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    def _component(self):
        if DATA_TIMER is None:
            return None
        data = self.hass.data.get(DATA_TIMER)
        return getattr(data, "component", None)

    def available(self) -> bool:
        return self._component() is not None

    def _entity(self, entity_id: str):
        entity = self._component().get_entity(entity_id)
        if entity is None:
            raise LookupError(f"{entity_id} is not loaded")
        return entity

    async def async_add(self, record: dict[str, Any]) -> None:
        component = self._component()
        entity_id = record["timer_entity_id"]
        if component.get_entity(entity_id) is not None:
            return  # still there after an entry reload
        entity = NexxTimer.from_yaml(
            {
                "id": entity_id.split(".", 1)[1],
                "name": record["name"],
                "duration": _hms(record["duration_seconds"]),
                "restore": True,
            }
        )
        entity.nexx_attributes = tc.entity_attributes(record)
        await component.async_add_entities([entity])

    def start(self, entity_id: str, seconds: int) -> None:
        self._entity(entity_id).async_start(timedelta(seconds=seconds))

    def pause(self, entity_id: str) -> None:
        self._entity(entity_id).async_pause()

    def cancel(self, entity_id: str) -> None:
        self._entity(entity_id).async_cancel()

    async def async_remove(self, entity_id: str) -> None:
        component = self._component()
        if component is not None and component.get_entity(entity_id) is not None:
            await component.async_remove_entity(entity_id)
