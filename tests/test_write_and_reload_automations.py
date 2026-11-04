"""Behaviour tests for the automations.yaml write paths.

Run from the tests folder (see tests/conftest.py):

    cd tests && ../.venv/bin/python -m pytest -q -p no:cacheprovider test_write_and_reload_automations.py

The upsert and lock tests use a fake ``hass`` and run anywhere. The first three
tests need the ``hass`` fixture of pytest-homeassistant-custom-component and
are skipped when it is not installed.
"""
from __future__ import annotations

import pytest

import ha_stubs

ha_stubs.install()  # only does anything when Home Assistant is not installed

from core.ha_primitives import write_and_reload_automations  # noqa: E402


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


# ---------------------------------------------------------------------------
# upsert_automation and the shared write lock
#
# These use a small fake ``hass`` (and patch the HA validator / registry in
# core.ha_primitives), so they do not depend on a running HA instance.
# ---------------------------------------------------------------------------

import asyncio
import types

import yaml

import core.ha_primitives as prim  # noqa: E402
from core.automation_merge import config_hash

SENSOR = "sensor.nexx_automations_updated"


class _FakeHass:
    def __init__(self, config_dir):
        self.config = types.SimpleNamespace(config_dir=str(config_dir))
        self.calls = []
        self.sensor = {}
        self.services = types.SimpleNamespace(async_call=self._async_call)
        self.states = types.SimpleNamespace(async_set=self._async_set)
        self.on_reload = None
        self.reload_error = None

    async def _async_call(self, domain, service, data=None, blocking=False, **kw):
        self.calls.append((domain, service, blocking))
        await asyncio.sleep(0)  # yield, like a real reload would
        if self.reload_error:
            raise self.reload_error
        if self.on_reload:
            self.on_reload()

    def _async_set(self, entity_id, state, attributes=None):
        self.sensor[entity_id] = (state, attributes or {})

    async def async_add_executor_job(self, fn, *args):
        result = fn(*args)
        await asyncio.sleep(0)  # a real executor hop lets other tasks run
        return result


class _FakeRegistry:
    def async_get_entity_id(self, domain, platform, unique_id):
        assert (domain, platform) == ("automation", "automation")
        return f"automation.{unique_id}"


@pytest.fixture
def fake(tmp_path, monkeypatch):
    async def ok(**kwargs):
        return kwargs["config"]

    monkeypatch.setattr(prim, "_async_validate_config_item", ok)
    # The module-level lock binds to the first loop that contends for it, and
    # each test runs on its own loop, so give every test a fresh one.
    monkeypatch.setattr(prim, "_AUTOMATIONS_LOCK", asyncio.Lock())
    monkeypatch.setattr(prim.er, "async_get", lambda hass: _FakeRegistry())
    return _FakeHass(tmp_path), tmp_path / "automations.yaml"


def _file_ids(path):
    return [a["id"] for a in yaml.safe_load(path.read_text())]


@pytest.mark.asyncio
async def test_upsert_creates_and_returns_hash(fake):
    hass, path = fake
    entry = _valid("u1")
    res = await prim.upsert_automation(hass, {"automation": entry})
    assert res["success"] is True
    assert res["data"]["id"] == "u1"
    assert res["data"]["entity_id"] == "automation.u1"
    assert res["data"]["hash"] == config_hash(entry)
    assert yaml.safe_load(path.read_text()) == [entry]


@pytest.mark.asyncio
async def test_upsert_replaces_keeping_others_and_order(fake):
    hass, path = fake
    for aid in ("a", "b", "c"):
        await prim.upsert_automation(hass, {"automation": _valid(aid)})
    res = await prim.upsert_automation(
        hass, {"automation": _valid("b", "renamed")})
    assert res["success"] is True
    data = yaml.safe_load(path.read_text())
    assert [a["id"] for a in data] == ["a", "b", "c"]
    assert data[1]["alias"] == "renamed"


@pytest.mark.asyncio
async def test_upsert_if_match_mismatch_returns_conflict_and_leaves_file(fake):
    hass, path = fake
    await prim.upsert_automation(hass, {"automation": _valid("a")})
    before = path.read_text()
    res = await prim.upsert_automation(
        hass, {"automation": _valid("a", "other"), "if_match": "stale"})
    assert res["success"] is False and res["code"] == "conflict"
    assert path.read_text() == before


@pytest.mark.asyncio
async def test_upsert_if_match_correct_hash_succeeds(fake):
    hass, path = fake
    first = _valid("a")
    await prim.upsert_automation(hass, {"automation": first})
    res = await prim.upsert_automation(
        hass, {"automation": _valid("a", "new"), "if_match": config_hash(first)})
    assert res["success"] is True
    assert yaml.safe_load(path.read_text())[0]["alias"] == "new"


@pytest.mark.asyncio
async def test_upsert_must_exist_returns_not_found(fake):
    hass, path = fake
    res = await prim.upsert_automation(
        hass, {"automation": _valid("ghost"), "must_exist": True})
    assert res["success"] is False and res["code"] == "not_found"
    assert not path.exists()


@pytest.mark.asyncio
async def test_upsert_invalid_returns_invalid_and_leaves_file(fake, monkeypatch):
    hass, path = fake
    await prim.upsert_automation(hass, {"automation": _valid("a")})
    before = path.read_text()

    async def boom(**kwargs):
        raise ValueError("bad trigger")

    monkeypatch.setattr(prim, "_async_validate_config_item", boom)
    res = await prim.upsert_automation(hass, {"automation": _valid("b")})
    assert res["success"] is False and res["code"] == "invalid"
    assert path.read_text() == before


@pytest.mark.asyncio
async def test_upsert_reload_is_blocking(fake):
    hass, _ = fake
    await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert hass.calls == [("automation", "reload", True)]


@pytest.mark.asyncio
async def test_upsert_sets_sensor(fake):
    hass, _ = fake
    await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert hass.sensor[SENSOR][1]["reason"] == "created"
    await prim.upsert_automation(hass, {"automation": _valid("a", "v2")})
    assert hass.sensor[SENSOR][1]["reason"] == "updated"


@pytest.mark.asyncio
async def test_transactional_write_rereads_file(fake):
    hass, path = fake
    stale = [_valid("old")]  # what the caller read earlier
    path.write_text(yaml.dump([_valid("old"), _valid("landed-meanwhile")]))
    res = await prim.write_and_reload_automations(
        hass, {"automations": stale + [_valid("new")], "new_ids": ["new"]})
    assert res["success"] is True and res["data"]["created"] == ["new"]
    assert _file_ids(path) == ["old", "landed-meanwhile", "new"]


@pytest.mark.asyncio
async def test_concurrent_upserts_keep_both(fake):
    hass, path = fake
    r1, r2 = await asyncio.gather(
        prim.upsert_automation(hass, {"automation": _valid("one")}),
        prim.upsert_automation(hass, {"automation": _valid("two")}),
    )
    assert r1["success"] and r2["success"]
    assert sorted(_file_ids(path)) == ["one", "two"]


@pytest.mark.asyncio
async def test_delete_takes_lock(fake):
    hass, path = fake
    path.write_text(yaml.dump([_valid("victim")]))
    r_del, r_up = await asyncio.gather(
        prim.delete_automation_entry(hass, {"automation_id": "victim"}),
        prim.upsert_automation(hass, {"automation": _valid("keeper")}),
    )
    assert r_del["success"] and r_up["success"]
    assert _file_ids(path) == ["keeper"]


@pytest.mark.asyncio
async def test_upsert_unparsable_file_returns_write_failed_and_stays(fake):
    hass, path = fake
    path.write_text("- id: [unclosed\n  alias: {")
    before = path.read_text()
    res = await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert res["success"] is False and res["code"] == "write_failed"
    assert path.read_text() == before
    assert hass.calls == []


@pytest.mark.asyncio
async def test_upsert_must_exist_on_existing_id_succeeds(fake):
    hass, path = fake
    await prim.upsert_automation(hass, {"automation": _valid("a")})
    res = await prim.upsert_automation(
        hass, {"automation": _valid("a", "v2"), "must_exist": True})
    assert res["success"] is True
    assert yaml.safe_load(path.read_text())[0]["alias"] == "v2"


@pytest.mark.asyncio
async def test_upsert_if_match_on_missing_id_returns_conflict(fake):
    hass, path = fake
    await prim.upsert_automation(hass, {"automation": _valid("a")})
    before = path.read_text()
    res = await prim.upsert_automation(
        hass, {"automation": _valid("gone"), "if_match": "anything"})
    assert res["success"] is False and res["code"] == "conflict"
    assert path.read_text() == before


@pytest.mark.asyncio
async def test_upsert_reload_failure_returns_reload_failed(fake):
    hass, path = fake
    hass.reload_error = RuntimeError("reload boom")
    res = await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert res["success"] is False and res["code"] == "reload_failed"
    assert _file_ids(path) == ["a"]  # the file did change
    assert SENSOR not in hass.sensor
