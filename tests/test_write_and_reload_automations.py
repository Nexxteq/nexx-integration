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
import threading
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
async def test_upsert_checks_and_dumps_off_the_event_loop_still_under_the_lock(fake, monkeypatch):
    # Both take hundreds of ms on a big file, which would stall all of HA.
    hass, *_ = fake
    loop = asyncio.get_running_loop()
    loop_thread = threading.current_thread()

    async def in_a_thread(fn, *args):
        return await loop.run_in_executor(None, fn, *args)

    hass.async_add_executor_job = in_a_thread
    calls = []

    def watched(real, name):
        def run(*args, **kwargs):
            calls.append((name, threading.current_thread() is loop_thread, prim._AUTOMATIONS_LOCK.locked()))
            return real(*args, **kwargs)
        return run

    monkeypatch.setattr(prim, "check_merge_integrity", watched(prim.check_merge_integrity, "check"))
    monkeypatch.setattr(prim.yaml, "dump", watched(prim.yaml.dump, "dump"))

    res = await prim.upsert_automation(hass, {"automation": _valid("a")})

    assert res["success"] is True
    assert {name for name, _, _ in calls} == {"check", "dump"}
    assert [c for c in calls if c[1]] == [], "ran on the event loop"
    assert [c for c in calls if not c[2]] == [], "ran outside the lock"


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


# ---------------------------------------------------------------------------
# A file with hand-written entries: one odd entry must not block the house,
# and must come back unchanged from every kind of write.
# ---------------------------------------------------------------------------

HAND_WRITTEN = """\
- alias: Sem id
  triggers:
  - trigger: time
    at: '08:00:00'
  actions:
  - delay: '00:00:01'
- id: 1234
  alias: Id numerico
  description: 2026-11-04
  triggers:
  - trigger: time
    at: '08:00:00'
  actions:
  - delay: '00:00:01'
"""


def _without_string_id(path):
    return [a for a in yaml.safe_load(path.read_text())
            if not isinstance(a.get("id"), str)]


def _hand_written():
    return yaml.safe_load(HAND_WRITTEN)


@pytest.mark.asyncio
async def test_create_in_a_file_with_hand_written_entries(fake):
    hass, path = fake
    path.write_text(HAND_WRITTEN)
    res = await prim.upsert_automation(hass, {"automation": _valid("new")})
    assert res["success"] is True, res
    assert _without_string_id(path) == _hand_written()
    assert [a.get("id") for a in yaml.safe_load(path.read_text())] == [None, 1234, "new"]


@pytest.mark.asyncio
async def test_update_in_a_file_with_hand_written_entries(fake):
    hass, path = fake
    path.write_text(HAND_WRITTEN + yaml.dump([_valid("a")], sort_keys=False))
    res = await prim.upsert_automation(hass, {
        "automation": _valid("a", "v2"),
        "if_match": config_hash(_valid("a")),
        "must_exist": True,
    })
    assert res["success"] is True, res
    assert _without_string_id(path) == _hand_written()
    assert yaml.safe_load(path.read_text())[2]["alias"] == "v2"


@pytest.mark.asyncio
async def test_delete_in_a_file_with_hand_written_entries(fake):
    hass, path = fake
    path.write_text(HAND_WRITTEN + yaml.dump([_valid("a")], sort_keys=False))
    res = await prim.delete_automation_entry(hass, {"automation_id": "a"})
    assert res["success"] is True, res
    assert yaml.safe_load(path.read_text()) == _hand_written()


@pytest.mark.asyncio
async def test_assistant_add_in_a_file_with_hand_written_entries(fake):
    hass, path = fake
    path.write_text(HAND_WRITTEN)
    # The add-on sends the list it read plus the new entries, and names the new ids.
    res = await prim.write_and_reload_automations(hass, {
        "automations": _hand_written() + [_valid("new")],
        "new_ids": ["new"],
    })
    assert res["success"] is True, res
    assert res["data"]["created"] == ["new"]
    assert _without_string_id(path) == _hand_written()


@pytest.mark.asyncio
async def test_assistant_add_with_a_list_as_an_id_in_the_file(fake):
    hass, path = fake
    odd = [{"id": [1, 2], "alias": "Lista", "triggers": [], "actions": []}]
    path.write_text(yaml.dump(odd))
    res = await prim.write_and_reload_automations(hass, {
        "automations": odd + [_valid("new")],
        "new_ids": ["new"],
    })
    assert res["success"] is True, res
    assert yaml.safe_load(path.read_text())[0] == odd[0]


@pytest.mark.asyncio
async def test_update_aimed_at_the_text_of_an_integer_id_is_not_found(fake):
    hass, path = fake
    path.write_text(HAND_WRITTEN)
    res = await prim.upsert_automation(
        hass, {"automation": _valid("1234"), "must_exist": True})
    assert res["success"] is False and res["code"] == "not_found"
    assert path.read_text() == HAND_WRITTEN
    assert hass.calls == []


@pytest.mark.asyncio
async def test_write_of_the_text_of_an_integer_id_is_refused(fake):
    # Without must_exist this would add a twin beside the integer entry.
    hass, path = fake
    path.write_text(HAND_WRITTEN)
    res = await prim.upsert_automation(hass, {"automation": _valid("1234")})
    assert res["success"] is False and res["code"] == "write_failed"
    assert "duplicate" in res["error"]
    assert path.read_text() == HAND_WRITTEN
    assert hass.calls == []


@pytest.mark.asyncio
async def test_delete_aimed_at_the_text_of_an_integer_id_finds_nothing(fake):
    hass, path = fake
    path.write_text(HAND_WRITTEN)
    res = await prim.delete_automation_entry(hass, {"automation_id": "1234"})
    assert res["success"] is False
    assert path.read_text() == HAND_WRITTEN


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, 1234, "", ["a"]])
async def test_upsert_still_needs_a_string_id_on_what_it_writes(fake, bad):
    hass, path = fake
    path.write_text(HAND_WRITTEN)
    res = await prim.upsert_automation(hass, {"automation": _valid(bad)})
    assert res["success"] is False and res["code"] == "invalid"
    assert path.read_text() == HAND_WRITTEN


@pytest.mark.asyncio
async def test_assistant_add_refuses_a_non_string_new_id(fake):
    hass, path = fake
    path.write_text(yaml.dump([_valid("a")]))
    before = path.read_text()
    res = await prim.write_and_reload_automations(hass, {
        "automations": [_valid("a"), _valid(99)],
        "new_ids": [99],
    })
    assert res["success"] is False and "string id" in res["error"]
    assert path.read_text() == before
    assert hass.calls == []


@pytest.mark.asyncio
async def test_assistant_add_refuses_a_new_duplicate(fake):
    hass, path = fake
    path.write_text(yaml.dump([_valid("a")]))
    before = path.read_text()
    res = await prim.write_and_reload_automations(hass, {
        "automations": [_valid("a", "second")],
        "new_ids": ["a"],
    })
    assert res["success"] is False and "duplicate" in res["error"]
    assert path.read_text() == before


@pytest.mark.asyncio
async def test_a_duplicate_already_in_the_file_does_not_block_a_create(fake):
    hass, path = fake
    twins = [_valid("a", "first"), _valid("a", "second")]
    path.write_text(yaml.dump(twins, sort_keys=False))
    res = await prim.upsert_automation(hass, {"automation": _valid("new")})
    assert res["success"] is True, res
    assert yaml.safe_load(path.read_text())[:2] == twins


@pytest.mark.asyncio
async def test_updating_a_duplicate_changes_the_first_and_keeps_the_second(fake):
    hass, path = fake
    twins = [_valid("a", "first"), _valid("a", "second")]
    path.write_text(yaml.dump(twins, sort_keys=False))
    res = await prim.upsert_automation(hass, {"automation": _valid("a", "new")})
    assert res["success"] is True, res
    assert [a["alias"] for a in yaml.safe_load(path.read_text())] == ["new", "second"]


@pytest.mark.asyncio
async def test_a_non_mapping_entry_in_the_file_still_refuses_the_write(fake):
    hass, path = fake
    path.write_text("- just text\n")
    res = await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert res["success"] is False and res["code"] == "write_failed"
    assert path.read_text() == "- just text\n"
    assert hass.calls == []


@pytest.mark.asyncio
async def test_a_failed_round_trip_still_refuses_the_write(fake):
    # !!pairs loads as tuples, which dump with a Python tag safe_load can't read.
    hass, path = fake
    text = "- alias: Sem id\n  x: !!pairs [a: 1]\n"
    path.write_text(text)
    res = await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert res["success"] is False and res["code"] == "write_failed"
    assert "serialize" in res["error"]
    assert path.read_text() == text
    assert hass.calls == []


@pytest.mark.asyncio
async def test_a_nan_in_a_hand_written_entry_is_kept(fake):
    # PyYAML loads every .nan as one shared object, so it does compare equal after a
    # round trip. Nothing is lost, so this must not block.
    hass, path = fake
    path.write_text("- alias: Sem id\n  x: .nan\n")
    res = await prim.upsert_automation(hass, {"automation": _valid("a")})
    assert res["success"] is True, res
    assert "x: .nan" in path.read_text()


@pytest.mark.asyncio
async def test_a_hash_from_the_read_is_accepted_as_if_match_until_the_entry_changes(fake):
    # The add-on writes with the hash it got from the read: it must be the one
    # upsert compares, including for an entry holding a real date.
    from core.ha_primitives import read_automations_file

    hass, path = fake
    path.write_text(
        "- id: d\n  alias: Com data\n  description: 2026-11-04\n"
        "  triggers:\n  - trigger: time\n    at: '10:00:00'\n"
        "  actions:\n  - delay: '00:00:01'\n"
    )
    read = (await read_automations_file(hass, {}))["data"]
    entry = dict(read["automations"][0], alias="Mudado")

    res = await prim.upsert_automation(
        hass, {"automation": entry, "if_match": read["hashes"]["d"]})
    assert res["success"] is True, res
    assert yaml.safe_load(path.read_text())[0]["alias"] == "Mudado"

    # the same, stale, hash now conflicts
    res = await prim.upsert_automation(
        hass, {"automation": dict(entry, alias="Outra vez"),
               "if_match": read["hashes"]["d"]})
    assert res["success"] is False and res["code"] == "conflict"
    assert yaml.safe_load(path.read_text())[0]["alias"] == "Mudado"


# ---------------------------------------------------------------------------
# A deleted automation also leaves the entity registry
#
# Before, deleting from the file left the registry entry behind, and HA kept
# listing an "unavailable" automation with no config.
# ---------------------------------------------------------------------------

class _RecordingRegistry:
    def __init__(self, known=(), fail=False):
        self.known = set(known)
        self.removed = []
        self.fail = fail

    def async_get_entity_id(self, domain, platform, unique_id):
        assert (domain, platform) == ("automation", "automation")
        if self.fail:
            raise RuntimeError("registry down")
        return f"automation.{unique_id}" if unique_id in self.known else None

    def async_remove(self, entity_id):
        self.removed.append(entity_id)


@pytest.fixture
def registry(fake, monkeypatch):
    reg = _RecordingRegistry(known={"victim", "keeper", "gone"})
    monkeypatch.setattr(prim.er, "async_get", lambda hass: reg)
    return reg


@pytest.mark.asyncio
async def test_delete_removes_the_registry_entry(fake, registry):
    hass, path = fake
    path.write_text(yaml.dump([_valid("victim"), _valid("keeper")]))
    res = await prim.delete_automation_entry(hass, {"automation_id": "victim"})
    assert res["success"] is True
    assert registry.removed == ["automation.victim"]
    assert _file_ids(path) == ["keeper"]


@pytest.mark.asyncio
async def test_delete_of_a_missing_id_removes_nothing(fake, registry):
    hass, path = fake
    path.write_text(yaml.dump([_valid("keeper")]))
    res = await prim.delete_automation_entry(hass, {"automation_id": "victim"})
    assert res["success"] is False
    assert registry.removed == []


@pytest.mark.asyncio
async def test_delete_with_no_registry_entry_still_succeeds(fake, registry):
    hass, path = fake
    path.write_text(yaml.dump([_valid("unregistered")]))
    res = await prim.delete_automation_entry(hass, {"automation_id": "unregistered"})
    assert res["success"] is True
    assert registry.removed == []


@pytest.mark.asyncio
async def test_delete_survives_a_registry_failure(fake, monkeypatch):
    hass, path = fake
    monkeypatch.setattr(prim.er, "async_get",
                        lambda hass: _RecordingRegistry(fail=True))
    path.write_text(yaml.dump([_valid("victim")]))
    res = await prim.delete_automation_entry(hass, {"automation_id": "victim"})
    assert res["success"] is True
    assert yaml.safe_load(path.read_text()) == []


@pytest.mark.asyncio
async def test_delete_whose_reload_fails_keeps_the_registry_entry(fake, registry):
    hass, path = fake
    hass.reload_error = RuntimeError("reload broke")
    path.write_text(yaml.dump([_valid("victim")]))
    res = await prim.delete_automation_entry(hass, {"automation_id": "victim"})
    assert res["success"] is False
    assert registry.removed == []


@pytest.mark.asyncio
async def test_whole_list_write_forgets_only_the_dropped_ids(fake, registry):
    hass, path = fake
    path.write_text(yaml.dump([_valid("gone"), _valid("keeper")]))
    res = await prim.write_and_reload_automations(
        hass, {"automations": [_valid("keeper"), _valid("brand_new")]})
    assert res["success"] is True
    assert registry.removed == ["automation.gone"]


@pytest.mark.asyncio
async def test_whole_list_write_over_a_missing_file_forgets_nothing(fake, registry):
    hass, path = fake
    res = await prim.write_and_reload_automations(
        hass, {"automations": [_valid("keeper")]})
    assert res["success"] is True
    assert registry.removed == []
