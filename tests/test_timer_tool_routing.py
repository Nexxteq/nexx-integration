"""Tool callback routing for timers (root __init__.py ``_timer_tool``).

Contract primitives go to the timer manager; the old app's
``cancel_timed_action`` goes to ``_timer_cancel`` for a contract timer and to the
legacy cancel (helper + its automation) for a pool helper ``timer.hga_1..5``.
"""
from __future__ import annotations

import types

import pytest

import ha_stubs

root = ha_stubs.load_root_package()


class FakeManager:
    def __init__(self):
        self.calls = []

    async def async_create(self, args):
        self.calls.append(("create", args))
        return {"success": True, "data": {"timer": {}}}

    async def async_list(self, args):
        self.calls.append(("list", args))
        return {"success": True, "data": {"timers": []}}

    async def async_cancel(self, args):
        self.calls.append(("cancel", args))
        return {"success": True, "data": {"cancelled": {}}}


class FakeServices:
    def __init__(self):
        self.calls = []

    async def async_call(self, domain, service, data, blocking=False):
        self.calls.append((domain, service, data))


def _hass(manager):
    data = {root.DOMAIN: {"timers": manager}} if manager else {}
    return types.SimpleNamespace(data=data, services=FakeServices())


@pytest.mark.asyncio
async def test_contract_primitives_reach_the_manager():
    manager = FakeManager()
    hass = _hass(manager)
    assert (await root._timer_tool(hass, "_timer_create", {"mode": "x"}))["success"]
    assert (await root._timer_tool(hass, "_timer_list", {}))["success"]
    assert (await root._timer_tool(hass, "_timer_cancel", {"id": "3f9a1c07"}))["success"]
    assert [c[0] for c in manager.calls] == ["create", "list", "cancel"]


@pytest.mark.asyncio
async def test_other_tools_are_not_timer_calls():
    assert await root._timer_tool(_hass(FakeManager()), "_call_service", {}) is None
    assert await root._timer_tool(_hass(FakeManager()), "HassTurnOn", {}) is None


@pytest.mark.asyncio
async def test_without_manager_timer_unavailable():
    reply = await root._timer_tool(_hass(None), "_timer_list", {})
    assert reply["code"] == "timer_unavailable"


@pytest.mark.asyncio
async def test_old_app_cancel_of_contract_timer():
    manager = FakeManager()
    reply = await root._timer_tool(
        _hass(manager), "cancel_timed_action",
        {"timer_entity_id": "timer.hga_3f9a1c07", "cleanup": True},
    )
    assert reply["success"]
    assert manager.calls == [("cancel", {"timer_entity_id": "timer.hga_3f9a1c07"})]


@pytest.mark.asyncio
async def test_old_app_cancel_of_pool_helper(monkeypatch):
    deleted = []

    async def fake_read(hass):
        return [
            {"id": "a1", "alias": "[HGA Timer:timer.hga_1] Stop: Lamp"},
            {"id": "a2", "alias": "[HGA Timer:timer.hga_2] Stop: Fan"},
        ]

    async def fake_delete(hass, automation_id):
        deleted.append(automation_id)
        return True

    monkeypatch.setattr(root, "_read_automations_file", fake_read)
    monkeypatch.setattr(root, "_delete_automation_by_id", fake_delete)
    hass = _hass(FakeManager())
    reply = await root._timer_tool(
        hass, "cancel_timed_action", {"timer_entity_id": "timer.hga_1", "cleanup": True}
    )
    assert reply["success"]
    assert hass.services.calls == [("timer", "cancel", {"entity_id": "timer.hga_1"})]
    assert deleted == ["a1"]


@pytest.mark.asyncio
async def test_old_app_cancel_of_unknown_entity():
    reply = await root._timer_tool(
        _hass(FakeManager()), "cancel_timed_action", {"timer_entity_id": "light.x"}
    )
    assert reply["code"] == "invalid_args"
