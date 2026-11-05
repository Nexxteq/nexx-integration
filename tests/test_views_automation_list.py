"""Tests for the automation list view: it must say what happened to the file.

Exercises the real view classes from the root __init__.py, with a fake ``hass``
and the Home Assistant imports stubbed (see ha_stubs.load_root_package).

Named to be collected after test_config_flow_no_deadlock.py, whose own stubs have
to be installed first, like the other test files that use ha_stubs.
"""
from __future__ import annotations

import json
import types
from datetime import date

import pytest
import yaml

import ha_stubs

root = ha_stubs.load_root_package()
config_hash = root.config_hash

ADMIN = {"hass_user": types.SimpleNamespace(is_admin=True)}
NON_ADMIN = {"hass_user": types.SimpleNamespace(is_admin=False)}

ENTRY = """\
- id: a
  alias: Normal
"""


class _FakeHass:
    def __init__(self, config_dir):
        self.config = types.SimpleNamespace(config_dir=str(config_dir))

    async def async_add_executor_job(self, fn, *args):
        return fn(*args)


@pytest.fixture
def house(tmp_path):
    return _FakeHass(tmp_path), tmp_path / "automations.yaml"


async def _list(hass, request=None):
    res = await root.HGAAutomationCollectionView(hass).get(request or ADMIN)
    return res.status, json.loads(res.text)


# --- a file that can't be read is not an empty house ------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    "- id: a\n  x: !secret some_password\n",  # the live reproduction
    "- id: a\n  x: !include other.yaml\n",
    "- id: a\n  alias: [unclosed\n",
    "alias: a mapping, not a list\n",
    "just some text\n",
    "42\n",
], ids=["secret", "include", "malformed", "mapping", "text", "number"])
async def test_an_unreadable_file_answers_an_error_with_a_code(house, content):
    hass, path = house
    path.write_text(content)
    status, body = await _list(hass)
    assert status == 500
    assert body["code"] == "read_failed"


@pytest.mark.asyncio
async def test_a_file_that_is_not_utf8_answers_an_error_with_a_code(house):
    hass, path = house
    path.write_bytes(b"- id: a\n  alias: \xff\xfe\n")
    status, body = await _list(hass)
    assert status == 500
    assert body["code"] == "read_failed"


@pytest.mark.asyncio
async def test_a_missing_file_is_an_empty_list(house):
    hass, _ = house
    assert await _list(hass) == (200, {"automations": []})


@pytest.mark.asyncio
@pytest.mark.parametrize("content", ["", "# only a comment\n", "[]\n"])
async def test_an_empty_file_is_an_empty_list(house, content):
    hass, path = house
    path.write_text(content)
    assert await _list(hass) == (200, {"automations": []})


@pytest.mark.asyncio
async def test_a_readable_file_lists_config_and_hash(house):
    hass, path = house
    path.write_text(ENTRY)
    status, body = await _list(hass)
    assert status == 200
    entry = yaml.safe_load(ENTRY)[0]
    assert body == {"automations": [{"config": entry, "hash": config_hash(entry)}]}


@pytest.mark.asyncio
async def test_a_non_admin_is_still_forbidden_and_reads_nothing(house):
    hass, path = house
    path.write_text("- id: a\n  x: !secret some_password\n")
    status, body = await _list(hass, NON_ADMIN)
    assert status == 403
    assert "code" not in body


# --- a value JSON can't encode doesn't take the whole list down -------------


@pytest.mark.asyncio
@pytest.mark.parametrize("line,expected", [
    ("description: 2026-11-04", "2026-11-04"),
    ("description: 2026-11-04 10:30:00", "2026-11-04 10:30:00"),
], ids=["date", "datetime"])
async def test_a_date_value_is_listed_as_text(house, line, expected):
    hass, path = house
    path.write_text(f"- id: com_data\n  alias: Com data\n  {line}\n" + ENTRY)
    status, body = await _list(hass)
    assert status == 200
    assert [i["config"]["id"] for i in body["automations"]] == ["com_data", "a"]
    assert body["automations"][0]["config"]["description"] == expected


@pytest.mark.asyncio
async def test_a_date_deep_inside_an_entry_is_listed_as_text(house):
    hass, path = house
    path.write_text("- id: a\n  variables:\n    dias:\n    - quando: 2026-11-04\n")
    status, body = await _list(hass)
    assert status == 200
    assert body["automations"][0]["config"]["variables"]["dias"][0]["quando"] == "2026-11-04"


@pytest.mark.asyncio
async def test_the_listed_hash_is_the_hash_of_the_entry_as_on_disk(house):
    # Hashed from the parsed entry (a real date), not from the encoded text.
    # That this hash is the one upsert_automation accepts as if_match is tested
    # in test_write_and_reload_automations.py.
    hass, path = house
    path.write_text("- id: com_data\n  description: 2026-11-04\n")
    entry = yaml.safe_load(path.read_text())[0]
    _, body = await _list(hass)
    assert body["automations"][0]["hash"] == config_hash(entry)
    assert entry["description"] == date(2026, 11, 4)  # hashed as it is on disk


@pytest.mark.asyncio
async def test_an_unquoted_on_key_still_lists_without_a_hash(house):
    hass, path = house
    path.write_text("- id: a\n  on: x\n  alias: y\n")
    status, body = await _list(hass)
    assert status == 200
    assert body["automations"][0]["hash"] is None
    assert body["automations"][0]["config"]["true"] == "x"


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    "- id: a\n  2026-11-04: uma data como chave\n",
    "- id: a\n  x: .nan\n",
    "- id: a\n  x: .inf\n",
    "- &a\n  id: b\n  self: *a\n",
], ids=["date key", "nan", "infinity", "self reference"])
async def test_what_json_really_cannot_encode_answers_an_error_with_a_code(house, content):
    # Better one clear failure than a body the API can't parse or a code-less 500.
    hass, path = house
    path.write_text(content)
    status, body = await _list(hass)
    assert status == 500
    assert body["code"] == "read_failed"


# --- the other readers don't change (spec line 237) -------------------------


@pytest.mark.asyncio
async def test_the_shared_reader_still_answers_empty_on_failure(house):
    hass, path = house
    path.write_text("- id: a\n  x: !secret some_password\n")
    assert await root._read_automations_file(hass) == []


@pytest.mark.asyncio
async def test_get_by_id_still_answers_not_found_on_an_unreadable_file(house):
    hass, path = house
    path.write_text("- id: a\n  x: !secret some_password\n")
    res = await root.HGAAutomationView(hass).get({}, "a")
    assert res.status == 404


@pytest.mark.asyncio
async def test_get_by_id_still_finds_an_entry(house):
    hass, path = house
    path.write_text(ENTRY)
    res = await root.HGAAutomationView(hass).get({}, "a")
    assert res.status == 200
    assert json.loads(res.text)["alias"] == "Normal"


@pytest.mark.asyncio
async def test_get_by_id_encodes_a_date_value(house):
    # was a 500, so PUT and check on the entry gave 502 through the API. The
    # shared reader hands the view a real date, so this exercises the view's
    # own encoding (default=str), not the tool callback's.
    hass, path = house
    path.write_text("- id: d\n  alias: Com data\n  description: 2026-11-04\n  at: 2026-11-04 10:30:00\n")
    res = await root.HGAAutomationView(hass).get({}, "d")
    assert res.status == 200
    body = json.loads(res.text)
    assert body["description"] == "2026-11-04"
    assert body["at"] == "2026-11-04 10:30:00"


@pytest.mark.asyncio
async def test_get_by_id_of_a_healthy_entry_survives_a_date_key_elsewhere(house):
    # default=str doesn't apply to keys; the reader must not fail on them
    hass, path = house
    path.write_text(
        "- id: odd\n  variables:\n    2026-11-04: x\n" + ENTRY
    )
    res = await root.HGAAutomationView(hass).get({}, "a")
    assert res.status == 200
    assert json.loads(res.text)["alias"] == "Normal"
    assert [a["id"] for a in await root._read_automations_file(hass)] == ["odd", "a"]
