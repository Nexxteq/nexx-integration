"""core/timer_service.py: timers owned by the integration (contract v1).

Pure: a fake hass (states, bus, services), a fake store and a fake entity
adapter stand in for Home Assistant. Run:
    cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider test_timer_service.py
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import ha_stubs

ha_stubs.install()

from core import timer_contract as tc  # noqa: E402
from core import timer_service as ts  # noqa: E402

FIXTURES = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "timer-contract.fixtures.json").read_text()
)
NOW = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)


def _hms(seconds: int) -> str:
    h, rest = divmod(int(seconds), 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02}:{s:02}"


class FakeBus:
    def __init__(self):
        self.listeners: dict[str, list] = {}

    def async_listen(self, event_type, handler):
        self.listeners.setdefault(event_type, []).append(handler)

        def unsub():
            self.listeners[event_type].remove(handler)

        return unsub

    async def fire(self, event_type, data):
        for handler in list(self.listeners.get(event_type, [])):
            await handler(SimpleNamespace(event_type=event_type, data=data))


class FakeServices:
    def __init__(self):
        self.calls: list[tuple] = []
        self.failing: set[str] = set()

    async def async_call(self, domain, service, data, blocking=False):
        self.calls.append((domain, service, data["entity_id"]))
        if data["entity_id"] in self.failing:
            raise RuntimeError("device offline")


class FakeStates:
    def __init__(self):
        self.states: dict[str, SimpleNamespace] = {}

    def get(self, entity_id):
        return self.states.get(entity_id)

    def set(self, entity_id, state, attributes):
        self.states[entity_id] = SimpleNamespace(state=state, attributes=attributes)

    def async_set(self, entity_id, state, attributes):
        self.set(entity_id, state, attributes)


class FakeHass:
    def __init__(self):
        self.is_running = True
        self.bus = FakeBus()
        self.services = FakeServices()
        self.states = FakeStates()


class FakeStore:
    def __init__(self, records=None):
        self.records: dict[str, dict] = {}
        self._disk = {r["id"]: copy.deepcopy(r) for r in (records or [])}
        self.saves = 0

    async def async_load(self):
        self.records = copy.deepcopy(self._disk)

    async def async_save(self):
        self._disk = copy.deepcopy(self.records)
        self.saves += 1


class FakeEntities:
    """Timer entities as hass states. ``restored`` = what HA would restore."""

    def __init__(self, hass, clock, available=True):
        self.hass, self.clock, self._available = hass, clock, available
        self.entities: set[str] = set()
        self.restored: dict[str, tuple] = {}
        self.added: list[str] = []

    def available(self):
        return self._available

    async def async_add(self, record):
        eid = record["timer_entity_id"]
        if eid in self.entities:
            return
        self.entities.add(eid)
        self.added.append(eid)
        state, attrs = self.restored.get(eid, ("idle", {}))
        self.hass.states.set(eid, state, attrs)

    def start(self, eid, seconds):
        end = self.clock() + timedelta(seconds=seconds)
        self.hass.states.set(eid, "active", {"finishes_at": end.isoformat()})

    def pause(self, eid):
        st = self.hass.states.get(eid)
        left = datetime.fromisoformat(st.attributes["finishes_at"]) - self.clock()
        self.hass.states.set(eid, "paused", {"remaining": _hms(left.total_seconds())})

    def cancel(self, eid):
        self.hass.states.set(eid, "idle", {})

    async def async_remove(self, eid):
        self.entities.discard(eid)
        self.hass.states.states.pop(eid, None)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def _manager(records=None, available=True):
    hass, clock = FakeHass(), Clock()
    store = FakeStore(records)
    entities = FakeEntities(hass, clock, available)
    manager = ts.TimerManager(hass, store, entities, now=clock)
    return SimpleNamespace(
        hass=hass, clock=clock, store=store, entities=entities, manager=manager
    )


CREATE = {
    "mode": "for_duration",
    "entity_ids": ["light.kitchen"],
    "action": "turn_on",
    "duration_seconds": 120,
    "name": "Kitchen light for 2 min",
}


# ---- create ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_for_duration_runs_start_action_and_starts_entity():
    t = _manager()
    await t.manager.async_start()
    reply = await t.manager.async_create(CREATE)
    assert reply["success"] is True
    timer = reply["data"]["timer"]
    assert tc.record_problems(timer) == []
    assert timer["state"] == "active"
    assert timer["finishes_at"] == (NOW + timedelta(seconds=120)).isoformat()
    assert timer["start_action"] == "turn_on" and timer["end_action"] == "turn_off"
    assert reply["data"]["start_errors"] == []
    assert t.hass.services.calls == [("homeassistant", "turn_on", "light.kitchen")]
    assert t.hass.states.get(timer["timer_entity_id"]).state == "active"
    assert t.store._disk[timer["id"]]["state"] == "active"
    # the app re-reads its timer.* ids when this sensor changes
    sensor = t.hass.states.get("sensor.nexx_automations_updated")
    assert sensor.attributes == {"reason": "timer_created", "timer_entity_id": timer["timer_entity_id"]}


@pytest.mark.asyncio
async def test_create_after_delay_runs_nothing_now():
    t = _manager()
    await t.manager.async_start()
    reply = await t.manager.async_create(
        {"mode": "after_delay", "entity_ids": ["cover.blinds"], "action": "turn_off",
         "duration_seconds": 60}
    )
    assert reply["success"] is True
    assert reply["data"]["timer"]["start_action"] is None
    assert t.hass.services.calls == []


@pytest.mark.asyncio
async def test_create_reports_failed_devices_but_keeps_the_timer():
    t = _manager()
    await t.manager.async_start()
    t.hass.services.failing.add("light.b")
    reply = await t.manager.async_create(CREATE | {"entity_ids": ["light.a", "light.b"]})
    assert reply["success"] is True
    assert reply["data"]["start_errors"] == [
        {"entity_id": "light.b", "error": "device offline"}
    ]
    assert len(t.manager.records) == 1


@pytest.mark.asyncio
async def test_create_invalid_args():
    t = _manager()
    await t.manager.async_start()
    reply = await t.manager.async_create(CREATE | {"mode": "later"})
    assert reply == {"success": False, "error": reply["error"], "code": "invalid_args"}
    assert t.manager.records == {}


@pytest.mark.asyncio
async def test_create_limit_reached():
    t = _manager()
    await t.manager.async_start()
    for _ in range(tc.MAX_TIMERS):
        assert (await t.manager.async_create(CREATE))["success"]
    reply = await t.manager.async_create(CREATE)
    assert reply["code"] == "limit_reached"
    assert len(t.manager.records) == tc.MAX_TIMERS


@pytest.mark.asyncio
async def test_no_cap_of_five():
    t = _manager()
    await t.manager.async_start()
    ids = {(await t.manager.async_create(CREATE))["data"]["timer"]["id"] for _ in range(6)}
    assert len(ids) == 6


@pytest.mark.asyncio
async def test_create_without_timer_component():
    t = _manager(available=False)
    await t.manager.async_start()
    reply = await t.manager.async_create(CREATE)
    assert reply["code"] == "timer_unavailable"


# ---- list / cancel ---------------------------------------------------------


@pytest.mark.asyncio
async def test_list_oldest_first_and_follows_pause():
    t = _manager()
    await t.manager.async_start()
    first = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.clock.now = NOW + timedelta(seconds=10)
    second = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.entities.pause(first["timer_entity_id"])
    await t.hass.bus.fire("timer.paused", {"entity_id": first["timer_entity_id"]})
    timers = (await t.manager.async_list())["data"]["timers"]
    assert [x["id"] for x in timers] == [first["id"], second["id"]]
    assert timers[0]["state"] == "paused"
    assert timers[0]["finishes_at"] is None
    assert timers[0]["remaining_seconds"] == 110
    assert all(tc.record_problems(x) == [] for x in timers)
    assert t.store._disk[first["id"]]["state"] == "paused"


@pytest.mark.asyncio
async def test_cancel_by_id_and_by_entity_never_runs_end_action():
    t = _manager()
    await t.manager.async_start()
    a = (await t.manager.async_create(CREATE))["data"]["timer"]
    b = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.hass.services.calls.clear()
    reply = await t.manager.async_cancel({"id": a["id"]})
    assert reply["success"] and reply["data"]["cancelled"]["id"] == a["id"]
    reply = await t.manager.async_cancel({"timer_entity_id": b["timer_entity_id"]})
    assert reply["success"]
    assert t.manager.records == {} and t.store._disk == {}
    assert t.entities.entities == set()
    assert t.hass.services.calls == []


@pytest.mark.asyncio
async def test_cancel_errors():
    t = _manager()
    await t.manager.async_start()
    assert (await t.manager.async_cancel({"id": "deadbeef"}))["code"] == "not_found"
    assert (await t.manager.async_cancel({}))["code"] == "invalid_args"


@pytest.mark.asyncio
async def test_cancel_from_ha_service_drops_record():
    t = _manager()
    await t.manager.async_start()
    a = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.hass.services.calls.clear()
    t.entities.cancel(a["timer_entity_id"])
    await t.hass.bus.fire("timer.cancelled", {"entity_id": a["timer_entity_id"]})
    assert t.manager.records == {}
    assert t.entities.entities == set()
    assert t.hass.services.calls == []


# ---- finish ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_finish_runs_end_action_and_removes():
    t = _manager()
    await t.manager.async_start()
    a = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.hass.services.calls.clear()
    t.clock.now = NOW + timedelta(seconds=120)
    await t.hass.bus.fire(
        "timer.finished", {"entity_id": a["timer_entity_id"], "finished_at": a["finishes_at"]}
    )
    assert t.hass.services.calls == [("homeassistant", "turn_off", "light.kitchen")]
    assert t.manager.records == {} and t.entities.entities == set()
    # a second finished event for the same timer does nothing
    await t.hass.bus.fire(
        "timer.finished", {"entity_id": a["timer_entity_id"], "finished_at": a["finishes_at"]}
    )
    assert len(t.hass.services.calls) == 1


@pytest.mark.asyncio
async def test_finish_ignores_other_timers():
    t = _manager()
    await t.manager.async_start()
    await t.hass.bus.fire("timer.finished", {"entity_id": "timer.hga_1"})
    await t.hass.bus.fire("timer.finished", {"entity_id": "timer.hga_0badc0de"})
    assert t.hass.services.calls == []


@pytest.mark.asyncio
async def test_late_after_delay_is_skipped_but_for_duration_undo_runs():
    t = _manager()
    await t.manager.async_start()
    late = (await t.manager.async_create(CREATE | {"mode": "after_delay"}))["data"]["timer"]
    undo = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.hass.services.calls.clear()
    t.clock.now = NOW + timedelta(hours=2)
    for timer in (late, undo):
        await t.hass.bus.fire(
            "timer.finished",
            {"entity_id": timer["timer_entity_id"], "finished_at": timer["finishes_at"]},
        )
    assert t.hass.services.calls == [("homeassistant", "turn_off", "light.kitchen")]
    assert t.manager.records == {}


# ---- restart ---------------------------------------------------------------


def _stored(record_index=0, **patch):
    return copy.deepcopy(FIXTURES["records"][record_index]) | patch


@pytest.mark.asyncio
async def test_startup_adds_stored_timers_and_keeps_restored_state():
    rec = _stored(0)
    t = _manager([rec])
    t.entities.restored[rec["timer_entity_id"]] = (
        "active", {"finishes_at": rec["finishes_at"]}
    )
    await t.manager.async_start()
    assert t.entities.added == [rec["timer_entity_id"]]
    assert t.manager.records[rec["id"]]["state"] == "active"
    assert t.hass.services.calls == []
    # listeners were in place: a finished event now runs the end action
    await t.hass.bus.fire(
        "timer.finished", {"entity_id": rec["timer_entity_id"], "finished_at": rec["finishes_at"]}
    )
    assert t.manager.records == {}


@pytest.mark.asyncio
async def test_startup_without_saved_state_restarts_with_time_left():
    finishes = NOW + timedelta(seconds=300)
    rec = _stored(0, finishes_at=finishes.isoformat())
    t = _manager([rec])
    await t.manager.async_start()
    st = t.hass.states.get(rec["timer_entity_id"])
    assert st.state == "active"
    assert st.attributes["finishes_at"] == finishes.isoformat()


@pytest.mark.asyncio
async def test_startup_without_saved_state_restores_paused():
    rec = _stored(1)
    t = _manager([rec])
    await t.manager.async_start()
    st = t.hass.states.get(rec["timer_entity_id"])
    assert st.state == "paused"
    assert t.manager.records[rec["id"]]["remaining_seconds"] == rec["remaining_seconds"]


@pytest.mark.asyncio
async def test_startup_timer_that_ended_while_down_finishes():
    rec = _stored(0, finishes_at=(NOW - timedelta(minutes=5)).isoformat())
    t = _manager([rec])
    await t.manager.async_start()
    assert t.hass.services.calls == [
        ("homeassistant", rec["end_action"], e) for e in rec["entity_ids"]
    ]
    assert t.manager.records == {} and t.entities.entities == set()


@pytest.mark.asyncio
async def test_startup_finish_waits_until_ha_has_started():
    rec = _stored(0, finishes_at=(NOW - timedelta(minutes=5)).isoformat())
    t = _manager([rec])
    t.hass.is_running = False
    await t.manager.async_start()
    # HA's own restore also fires timer.finished for it: queued once, not run
    await t.hass.bus.fire(
        "timer.finished", {"entity_id": rec["timer_entity_id"], "finished_at": rec["finishes_at"]}
    )
    assert t.hass.services.calls == []
    assert rec["id"] in t.manager.records
    t.hass.is_running = True
    await t.manager.async_run_pending()
    assert t.hass.services.calls == [
        ("homeassistant", rec["end_action"], e) for e in rec["entity_ids"]
    ]
    assert t.manager.records == {} and t.entities.entities == set()
    await t.manager.async_run_pending()
    assert len(t.hass.services.calls) == len(rec["entity_ids"])


@pytest.mark.asyncio
async def test_cancel_returns_the_current_state():
    t = _manager()
    await t.manager.async_start()
    a = (await t.manager.async_create(CREATE))["data"]["timer"]
    t.entities.pause(a["timer_entity_id"])  # no event handled yet
    reply = await t.manager.async_cancel({"id": a["id"]})
    assert reply["data"]["cancelled"]["state"] == "paused"


@pytest.mark.asyncio
async def test_startup_drops_invalid_records():
    bad = _stored(0, mode="sometime")
    t = _manager([bad])
    await t.manager.async_start()
    assert t.manager.records == {} and t.store._disk == {}
    assert t.entities.added == []


@pytest.mark.asyncio
async def test_stop_removes_listeners():
    t = _manager()
    await t.manager.async_start()
    t.manager.async_stop()
    assert all(not handlers for handlers in t.hass.bus.listeners.values())


# ---- helpers ---------------------------------------------------------------


def test_parse_hms():
    assert ts.parse_hms("0:01:50") == 110
    assert ts.parse_hms("24:00:00") == 86400
    assert ts.parse_hms("1 day, 0:00:00") is None
    assert ts.parse_hms(None) is None
