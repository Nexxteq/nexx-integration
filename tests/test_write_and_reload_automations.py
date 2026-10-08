"""Behaviour tests for the two-phase (new_ids) write path.

Requires a Home Assistant test environment (pytest-homeassistant-custom-component
or equivalent) because it exercises _async_validate_config_item. Run in CI.
"""
from __future__ import annotations

import pytest

from core.ha_primitives import write_and_reload_automations


def _valid(aid, alias="Pump on"):
    return {
        "id": aid,
        "alias": alias,
        "triggers": [{"trigger": "time", "at": "10:00:00"}],
        "actions": [{"action": "switch.turn_on",
                     "target": {"entity_id": "switch.pool_pump"}}],
    }


@pytest.mark.asyncio
async def test_rejects_new_without_alias(hass, tmp_path, monkeypatch):
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    no_alias = _valid("n1"); no_alias.pop("alias")
    res = await write_and_reload_automations(
        hass, {"automations": [no_alias], "new_ids": ["n1"]})
    assert res["success"] is True
    assert res["data"]["created"] == []
    assert res["data"]["failed"][0]["id"] == "n1"
    assert "missing alias" in res["data"]["failed"][0]["reason"]
    assert not (tmp_path / "automations.yaml").exists()


@pytest.mark.asyncio
async def test_partial_success_writes_valid_only(hass, tmp_path, monkeypatch):
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    good = _valid("g1")
    bad = _valid("b1"); bad["triggers"] = [{"trigger": "time", "at": "nope"}]
    res = await write_and_reload_automations(
        hass, {"automations": [good, bad], "new_ids": ["g1", "b1"]})
    assert res["data"]["created"] == ["g1"]
    assert [f["id"] for f in res["data"]["failed"]] == ["b1"]
    written = (tmp_path / "automations.yaml").read_text()
    assert "g1" in written and "b1" not in written


@pytest.mark.asyncio
async def test_legacy_path_unchanged(hass, tmp_path, monkeypatch):
    monkeypatch.setattr(hass.config, "config_dir", str(tmp_path))
    res = await write_and_reload_automations(
        hass, {"automations": [_valid("x1")]})  # no new_ids
    assert res["success"] is True
    assert res["data"]["count"] == 1
