"""read_automations_file hands out the hash of every entry, for if_match.

Run from the tests folder (see tests/conftest.py).
"""
from __future__ import annotations

import json
import types

import pytest

import ha_stubs

ha_stubs.install()  # only does anything when Home Assistant is not installed

from core.automation_merge import config_hash  # noqa: E402
from core.ha_primitives import read_automations_file  # noqa: E402


def _hass(tmp_path):
    return types.SimpleNamespace(config=types.SimpleNamespace(config_dir=str(tmp_path)))


async def _read(tmp_path, content):
    (tmp_path / "automations.yaml").write_text(content)
    return await read_automations_file(_hass(tmp_path), {})


@pytest.mark.asyncio
async def test_hashes_match_config_hash_of_each_entry(tmp_path):
    res = await _read(tmp_path, "- id: a\n  alias: A\n- id: b\n  alias: B\n  mode: single\n")
    assert res["success"] is True
    data = res["data"]
    assert [a["id"] for a in data["automations"]] == ["a", "b"]
    assert data["hashes"] == {a["id"]: config_hash(a) for a in data["automations"]}


@pytest.mark.asyncio
async def test_entries_without_a_string_id_get_no_hash(tmp_path):
    res = await _read(
        tmp_path,
        "- alias: Sem id\n- id: 1234\n  alias: Numerico\n- id: ''\n- just text\n- id: ok\n",
    )
    data = res["data"]
    assert list(data["hashes"]) == ["ok"]
    assert len(data["automations"]) == 5  # nothing is dropped from the list


@pytest.mark.asyncio
async def test_the_first_of_two_entries_with_one_id_is_hashed(tmp_path):
    res = await _read(tmp_path, "- id: a\n  alias: first\n- id: a\n  alias: second\n")
    assert res["data"]["hashes"] == {"a": config_hash({"id": "a", "alias": "first"})}


@pytest.mark.asyncio
async def test_an_entry_with_a_date_is_hashed_and_the_result_encodes(tmp_path):
    res = await _read(tmp_path, "- id: d\n  description: 2026-11-04\n")
    # the tool callback view encodes with plain json.dumps
    wire = json.loads(json.dumps(res))
    entry = wire["data"]["automations"][0]
    assert entry["description"] == "2026-11-04"
    assert wire["data"]["hashes"]["d"] == config_hash(
        {"id": "d", "description": __import__("datetime").date(2026, 11, 4)}
    )


@pytest.mark.asyncio
async def test_an_entry_that_cannot_be_hashed_does_not_fail_the_read(tmp_path):
    # unquoted `on:` key beside string keys: config_hash cannot sort them
    res = await _read(tmp_path, "- id: a\n  on: x\n  alias: A\n- id: b\n")
    assert res["success"] is True
    assert "b" in res["data"]["hashes"]


@pytest.mark.asyncio
async def test_a_missing_file_has_no_hashes(tmp_path):
    res = await read_automations_file(_hass(tmp_path), {})
    assert res == {"success": True, "data": {"automations": [], "hashes": {}}}
