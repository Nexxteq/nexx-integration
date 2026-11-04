"""Unit tests for the JSON-safe coercion used by the get_states primitive.

A fetch-all get_states includes entities whose attributes hold non-JSON types
(datetime, timedelta, tuples). The tool-callback response is encoded with
aiohttp's default JSON encoder, which raises on those — so the primitive must
normalize attribute values at the source. These tests pin that behaviour
without needing a Home Assistant runtime.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import ha_stubs

ha_stubs.install()  # no-op when Home Assistant is installed

from core.ha_primitives import _json_safe  # noqa: E402


def test_datetime_becomes_isoformat_string():
    dt = datetime(2026, 10, 28, 12, 5, 31, tzinfo=timezone.utc)
    assert _json_safe(dt) == dt.isoformat()


def test_date_becomes_isoformat_string():
    assert _json_safe(date(2026, 10, 28)) == "2026-10-28"


def test_timedelta_becomes_seconds():
    assert _json_safe(timedelta(minutes=2, seconds=30)) == 150.0


def test_nested_attributes_are_recursively_coerced():
    # Mirrors a sun.sun-style attribute bag with a nested datetime.
    attrs = {
        "friendly_name": "Sun",
        "next_rising": datetime(2026, 10, 29, 6, 30, tzinfo=timezone.utc),
        "elevation": -12.3,
        "rgb_color": (255, 0, 0),
        "schedule": [{"at": datetime(2026, 10, 28, 9, 0, tzinfo=timezone.utc)}],
    }
    safe = _json_safe(attrs)
    # The whole thing must now be JSON-serializable without a custom encoder.
    encoded = json.dumps(safe)
    assert isinstance(encoded, str)
    assert safe["next_rising"] == attrs["next_rising"].isoformat()
    assert safe["rgb_color"] == [255, 0, 0]  # tuple -> list
    assert safe["schedule"][0]["at"] == attrs["schedule"][0]["at"].isoformat()


def test_plain_json_values_pass_through_unchanged():
    value = {"a": 1, "b": 2.5, "c": "x", "d": True, "e": None, "f": [1, "two"]}
    assert _json_safe(value) == value


def test_unknown_object_falls_back_to_str():
    class Weird:
        def __str__(self) -> str:
            return "weird-repr"

    assert _json_safe(Weird()) == "weird-repr"


def test_dict_keys_are_stringified():
    assert _json_safe({1: "a"}) == {"1": "a"}
