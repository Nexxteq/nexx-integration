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


def test_entity_attributes_match_fixture():
    expected = FIXTURES["entity_states"][0]["attributes"]
    attrs = tc.entity_attributes(FIXTURES["records"][0])
    for key, value in attrs.items():
        assert expected[key] == value, key
    assert attrs["nexx_timer"] == tc.CONTRACT_VERSION


def test_legacy_cancel_maps_to_timer_cancel():
    legacy = FIXTURES["legacy_cancel"]
    assert tc.legacy_cancel_args(legacy["tool_name"], legacy["tool_args"]) == (
        legacy["same_as"]["tool_args"]
    )
    assert tc.legacy_cancel_args("other_tool", legacy["tool_args"]) is None


def test_timer_entity_id_for_id():
    assert tc.timer_entity_id("3f9a1c07") == "timer.hga_3f9a1c07"
    assert tc.is_timer_entity_id("timer.hga_3f9a1c07")
    assert not tc.is_timer_entity_id("timer.hga_1")


def test_default_name_is_generic():
    plan, _ = tc.normalise_create(FIXTURES["create_requests"][1]["args"])
    assert plan["name"] == "2 devices in 2 min"
    plan, _ = tc.normalise_create(FIXTURES["create_requests"][0]["args"])
    assert plan["name"] == "Kitchen for 10 min"
