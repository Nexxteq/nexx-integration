"""Timer contract v1 (docs/contracts/timer-contract.md) pinned by its fixtures.

Pure, no Home Assistant needed. The same fixture file is copied into the add-on
and the app; this test keeps the integration's own rules in line with it.
"""
from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT / "custom_components" / "nexx_integration"
FIXTURES = json.loads(
    (ROOT / "tests" / "fixtures" / "timer-contract.fixtures.json").read_text()
)


def _load():
    spec = importlib.util.spec_from_file_location(
        "timer_contract", REPO / "core" / "timer_contract.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tc = _load()


def test_fixture_version_matches_module():
    assert FIXTURES["contract"] == "timer"
    assert FIXTURES["version"] == tc.CONTRACT_VERSION


@pytest.mark.parametrize("record", FIXTURES["records"], ids=lambda r: r["id"])
def test_fixture_records_are_valid(record):
    assert tc.record_problems(record) == []


@pytest.mark.parametrize("case", FIXTURES["invalid_records"], ids=lambda c: c["why"])
def test_invalid_records_are_rejected(case):
    record = copy.deepcopy(FIXTURES["records"][0]) | case["patch"]
    assert tc.record_problems(record) != []


@pytest.mark.parametrize("case", FIXTURES["create_requests"], ids=lambda c: c["why"])
def test_create_requests_normalise(case):
    plan, code = tc.normalise_create(case["args"])
    assert code is None
    for key, value in case["expect"].items():
        assert plan[key] == value, key
    assert plan["name"]


@pytest.mark.parametrize("case", FIXTURES["create_errors"], ids=lambda c: c["why"])
def test_create_errors(case):
    plan, code = tc.normalise_create(case["args"])
    assert plan is None
    assert code == case["code"]


@pytest.mark.parametrize("index", [0, 1])
def test_entity_attributes_match_fixture(index):
    record = FIXTURES["records"][index]
    expected = FIXTURES["entity_states"][index]
    assert expected["entity_id"] == record["timer_entity_id"]
    assert expected["state"] == record["state"]
    attrs = tc.entity_attributes(record)
    contract_keys = {"nexx_timer", *tc.ATTRIBUTE_KEYS}
    assert set(attrs) == contract_keys
    assert {k: expected["attributes"][k] for k in contract_keys} == attrs
    assert expected["attributes"]["friendly_name"] == record["name"]
    assert attrs["nexx_timer"] == tc.CONTRACT_VERSION


@pytest.mark.parametrize("case", FIXTURES["invalid_paused_records"], ids=lambda c: c["why"])
def test_invalid_paused_records_are_rejected(case):
    record = copy.deepcopy(FIXTURES["records"][1]) | case["patch"]
    assert tc.record_problems(record) != []


@pytest.mark.parametrize("case", FIXTURES["cancel_requests"], ids=lambda c: c["why"])
def test_cancel_requests(case):
    timer_id, code = tc.cancel_target(case["args"])
    if "code" in case:
        assert (timer_id, code) == (None, case["code"])
    else:
        assert (timer_id, code) == (case["expect"]["id"], None)


def test_legacy_cancel_routes():
    legacy = FIXTURES["legacy_cancel"]
    assert legacy["route"] == "contract"
    assert tc.legacy_cancel_args(legacy["tool_name"], legacy["tool_args"]) == (
        legacy["same_as"]["tool_args"]
    )
    pool = legacy["pool_helper"]
    assert pool["route"] == "legacy"
    assert tc.legacy_cancel_args(pool["tool_name"], pool["tool_args"]) is None
    assert tc.legacy_cancel_args("other_tool", legacy["tool_args"]) is None
    assert tc.legacy_cancel_args("cancel_timed_action", None) is None


def test_timer_entity_id_for_id():
    assert tc.timer_entity_id("3f9a1c07") == "timer.hga_3f9a1c07"
    assert tc.is_timer_entity_id("timer.hga_3f9a1c07")
    assert not tc.is_timer_entity_id("timer.hga_1")
