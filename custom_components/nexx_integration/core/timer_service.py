"""Timers owned by the integration (docs/contracts/timer-contract.md, v1).

A timer is a record in the integration's store plus one HA ``timer`` entity,
``timer.hga_<id>``. This module holds the logic and no HA internals: the
store and the entity adapter (``core/timer_entities.py``) are passed in, so it
is tested with fakes.
"""
from __future__ import annotations

import logging
import math
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from . import timer_contract as tc

_LOGGER = logging.getLogger(__name__)

LATE_LIMIT = timedelta(minutes=30)
APP_SENSOR = "sensor.nexx_automations_updated"
EVENTS = (
    "timer.finished",
    "timer.cancelled",
    "timer.started",
    "timer.restarted",
    "timer.paused",
    "timer.changed",
)
_HMS_RE = re.compile(r"^(\d+):([0-5]\d):([0-5]\d)$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def parse_hms(value: Any) -> int | None:
    """Seconds in HA's timer duration text ``H:MM:SS``; None if it is not one."""
    if not isinstance(value, str):
        return None
    match = _HMS_RE.match(value)
    if not match:
        return None
    hours, minutes, seconds = (int(part) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _error(code: str, message: str) -> dict[str, Any]:
    return {"success": False, "error": message, "code": code}


class TimerManager:
    """Create, list, cancel and finish contract timers."""

    def __init__(
        self,
        hass: Any,
        store: Any,
        entities: Any,
        now: Callable[[], datetime] = _utcnow,
        is_started: Callable[[], bool] | None = None,
    ) -> None:
        self.hass = hass
        self._store = store
        self._entities = entities
        self._now = now
        self._is_started = is_started or (lambda: bool(hass.is_running))
        self._unsubs: list[Callable[[], None]] = []
        # Finishes seen while HA is still starting: run once it has started,
        # so the device integrations are loaded (timer id -> planned end).
        self._pending: dict[str, Any] = {}

    @property
    def records(self) -> dict[str, dict[str, Any]]:
        return self._store.records

    # ---- life cycle --------------------------------------------------------

    async def async_start(self) -> None:
        """Load the store, listen, then bring every stored timer back.

        Listeners come first, so a timer HA finishes while it is restored is
        never missed.
        """
        await self._store.async_load()
        for event_type in EVENTS:
            self._unsubs.append(self.hass.bus.async_listen(event_type, self._on_event))
        dropped = [
            timer_id
            for timer_id, record in self.records.items()
            if tc.record_problems(record)
        ]
        for timer_id in dropped:
            _LOGGER.warning("Dropping invalid stored timer %s", timer_id)
            self.records.pop(timer_id)
        if dropped:
            await self._store.async_save()
        if not self._entities.available():
            if self.records:
                _LOGGER.warning(
                    "HA timer component not loaded: %d stored timers wait", len(self.records)
                )
            return
        for record in list(self.records.values()):
            try:
                await self._entities.async_add(record)
                await self._recover(record)
            except Exception:  # one bad timer must not stop the others
                _LOGGER.exception("Could not restore timer %s", record["id"])

    def async_stop(self) -> None:
        """Stop listening. Records stay stored; entities that end meanwhile are
        finished by the next start (their state is idle, the record remains)."""
        while self._unsubs:
            self._unsubs.pop()()

    async def async_run_pending(self) -> None:
        """Run the finishes that came in while HA was starting."""
        pending, self._pending = self._pending, {}
        for timer_id, finished_at in pending.items():
            await self._finish(timer_id, finished_at)

    async def _recover(self, record: dict[str, Any]) -> None:
        """After adding the entity: keep HA's restored state, or rebuild it."""
        entity_id = record["timer_entity_id"]
        state = self.hass.states.get(entity_id)
        if state is not None and state.state in tc.STATES:
            self._sync(record)
            await self._store.async_save()
            return
        if record["id"] not in self.records or record["id"] in self._pending:
            return  # already finished, or finishing once HA has started
        if record["state"] == "paused":
            self._entities.start(entity_id, record["remaining_seconds"])
            self._entities.pause(entity_id)
        else:
            finishes_at = _parse_time(record["finishes_at"])
            left = (finishes_at - self._now()).total_seconds()
            if left <= 0:
                await self._finish_when_running(record["id"], record["finishes_at"])
                return
            self._entities.start(entity_id, math.ceil(left))
        self._sync(record)
        await self._store.async_save()

    # ---- tool callback primitives -----------------------------------------

    async def async_create(self, args: Any) -> dict[str, Any]:
        if not self._entities.available():
            return _error("timer_unavailable", "HA timer component is not loaded")
        plan, code = tc.normalise_create(args if isinstance(args, dict) else {})
        if code:
            return _error(code, "Invalid timer arguments")
        if len(self.records) >= tc.MAX_TIMERS:
            return _error("limit_reached", f"At most {tc.MAX_TIMERS} timers at once")
        timer_id = self._new_id()
        now = self._now()
        record = {
            "id": timer_id,
            "timer_entity_id": tc.timer_entity_id(timer_id),
            **plan,
            "created_at": now.isoformat(),
            "state": "active",
            "finishes_at": (now + timedelta(seconds=plan["duration_seconds"])).isoformat(),
            "remaining_seconds": None,
        }
        self.records[timer_id] = record
        await self._store.async_save()
        try:
            await self._entities.async_add(record)
            self._entities.start(record["timer_entity_id"], plan["duration_seconds"])
        except Exception as err:
            _LOGGER.exception("Could not start timer %s", timer_id)
            self.records.pop(timer_id, None)
            await self._store.async_save()
            await self._safe_remove(record["timer_entity_id"])
            return _error("timer_unavailable", f"Could not start the timer: {err}")
        self._sync(record)
        await self._store.async_save()
        start_errors: list[dict[str, str]] = []
        if record["start_action"]:
            start_errors = await self._run(record["start_action"], record["entity_ids"])
        self._notify_app("timer_created", record["timer_entity_id"])
        _LOGGER.info("Timer %s created: %s", timer_id, record["name"])
        return {
            "success": True,
            "data": {"timer": dict(record), "start_errors": start_errors},
        }

    async def async_list(self, _args: Any = None) -> dict[str, Any]:
        for record in self.records.values():
            self._sync(record)
        timers = sorted(self.records.values(), key=lambda r: r["created_at"])
        return {"success": True, "data": {"timers": [dict(r) for r in timers]}}

    async def async_cancel(self, args: Any) -> dict[str, Any]:
        timer_id, code = tc.cancel_target(args)
        if code:
            return _error(code, "Give exactly one of id or timer_entity_id")
        record = self.records.get(timer_id)
        if record is None:
            return _error("not_found", f"No timer {timer_id}")
        self._sync(record)
        self.records.pop(timer_id)
        self._pending.pop(timer_id, None)
        await self._store.async_save()
        entity_id = record["timer_entity_id"]
        try:
            self._entities.cancel(entity_id)
        except Exception:
            _LOGGER.exception("Could not cancel timer entity %s", entity_id)
        await self._safe_remove(entity_id)
        _LOGGER.info("Timer %s cancelled", timer_id)
        return {"success": True, "data": {"cancelled": record}}

    # ---- events ------------------------------------------------------------

    async def _on_event(self, event: Any) -> None:
        entity_id = event.data.get("entity_id")
        if not tc.is_timer_entity_id(entity_id):
            return
        timer_id = entity_id[len(tc.ENTITY_PREFIX):]
        record = self.records.get(timer_id)
        if record is None:
            return
        if event.event_type == "timer.finished":
            await self._finish_when_running(timer_id, event.data.get("finished_at"))
        elif event.event_type == "timer.cancelled":
            self.records.pop(timer_id, None)
            await self._store.async_save()
            await self._safe_remove(entity_id)
            _LOGGER.info("Timer %s cancelled in HA", timer_id)
        else:
            self._sync(record)
            await self._store.async_save()

    async def _finish_when_running(self, timer_id: str, finished_at: Any) -> None:
        if self._is_started():
            await self._finish(timer_id, finished_at)
        else:
            self._pending.setdefault(timer_id, finished_at)

    async def _finish(self, timer_id: str, finished_at: Any) -> None:
        record = self.records.pop(timer_id, None)
        if record is None:
            return  # already handled
        await self._store.async_save()
        planned = _parse_time(finished_at) or _parse_time(record.get("finishes_at"))
        late = planned is not None and self._now() - planned > LATE_LIMIT
        if late and record["mode"] == "after_delay":
            _LOGGER.warning(
                "TIMER_MISSED %s: ended at %s, more than %d min ago; action skipped",
                timer_id, planned.isoformat(), LATE_LIMIT.seconds // 60,
            )
        else:
            errors = await self._run(record["end_action"], record["entity_ids"])
            for err in errors:
                _LOGGER.warning("Timer %s: %s failed: %s", timer_id, err["entity_id"], err["error"])
        await self._safe_remove(record["timer_entity_id"])
        _LOGGER.info("Timer %s finished", timer_id)

    # ---- helpers -----------------------------------------------------------

    def _sync(self, record: dict[str, Any]) -> None:
        """Copy state, end time and time left from the timer entity."""
        state = self.hass.states.get(record["timer_entity_id"])
        if state is None:
            return
        if state.state == "active":
            finishes_at = _parse_time(state.attributes.get("finishes_at"))
            if finishes_at is not None:
                record.update(
                    state="active", finishes_at=finishes_at.isoformat(), remaining_seconds=None
                )
        elif state.state == "paused":
            remaining = parse_hms(state.attributes.get("remaining"))
            if remaining:
                record.update(state="paused", finishes_at=None, remaining_seconds=remaining)

    def _notify_app(self, reason: str, entity_id: str) -> None:
        """Apps track the timer.* ids they read at load and re-read them when
        this sensor changes, so a new timer entity shows up as a countdown."""
        self.hass.states.async_set(
            APP_SENSOR, self._now().isoformat(), {"reason": reason, "timer_entity_id": entity_id}
        )

    async def _run(self, action: str, entity_ids: list[str]) -> list[dict[str, str]]:
        errors: list[dict[str, str]] = []
        for entity_id in entity_ids:
            try:
                await self.hass.services.async_call(
                    "homeassistant", action, {"entity_id": entity_id}, blocking=True
                )
            except Exception as err:
                errors.append({"entity_id": entity_id, "error": str(err)})
        return errors

    async def _safe_remove(self, entity_id: str) -> None:
        try:
            await self._entities.async_remove(entity_id)
        except Exception:
            _LOGGER.exception("Could not remove timer entity %s", entity_id)

    def _new_id(self) -> str:
        while True:
            timer_id = secrets.token_hex(4)
            if timer_id not in self.records and self.hass.states.get(
                tc.timer_entity_id(timer_id)
            ) is None:
                return timer_id
