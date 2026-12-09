"""query_history honours start_time/end_time in the house time zone."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

import ha_stubs
import phase0_stubs

ha_stubs.install()
phase0_stubs.install()

from core import ha_primitives  # noqa: E402
from core.ha_primitives import _history_window  # noqa: E402
from homeassistant.components.homeassistant import exposed_entities  # noqa: E402

LISBON = ZoneInfo("Europe/Lisbon")
UTC = timezone.utc
NOW = datetime(2026, 11, 16, 14, 0, tzinfo=UTC)


def _utc(*a):
    return datetime(*a, tzinfo=UTC)


def test_naive_times_are_house_local():
    args = {"start_time": "2026-07-14T00:00:00", "end_time": "2026-07-15T00:00:00"}
    assert _history_window(args, LISBON, NOW) == (
        _utc(2026, 7, 13, 23),
        _utc(2026, 7, 14, 23),
    )


def test_aware_times_are_converted_not_relabelled():
    args = {
        "start_time": "2026-07-14T00:00:00-07:00",
        "end_time": "2026-07-14T12:00:00Z",
    }
    start, end = _history_window(args, LISBON, NOW)
    assert start == _utc(2026, 7, 14, 7)
    assert end == _utc(2026, 7, 14, 12)


def test_yesterday_across_fall_back_is_25h():
    args = {"start_time": "2026-10-25T00:00:00", "end_time": "2026-10-26T00:00:00"}
    start, end = _history_window(args, LISBON, NOW)
    assert end - start == timedelta(hours=25)


def test_end_is_capped_at_now():
    args = {"start_time": "2026-11-16T00:00:00", "end_time": "2026-11-17T00:00:00"}
    start, end = _history_window(args, LISBON, NOW)
    assert start == _utc(2026, 11, 16, 0)
    assert end == NOW


def test_inverted_or_unparseable_falls_back_to_hours_back():
    default = (NOW - timedelta(hours=24), NOW)
    for args in (
        {"start_time": "2026-11-15T10:00:00", "end_time": "2026-11-15T10:00:00"},
        {"start_time": "2026-11-15T12:00:00", "end_time": "2026-11-15T10:00:00"},
        {"start_time": "garbage", "end_time": "2026-11-15T10:00:00"},
        {"start_time": "2026-11-15T10:00:00"},
    ):
        assert _history_window(args, LISBON, NOW) == default
    assert _history_window({"start_time": "x", "hours_back": 6}, LISBON, NOW) == (
        NOW - timedelta(hours=6),
        NOW,
    )


def test_future_window_is_empty_at_now():
    args = {"start_time": "2026-11-20T00:00:00", "end_time": "2026-11-21T00:00:00"}
    assert _history_window(args, LISBON, NOW) == (NOW, NOW)
    args = {"start_time": "2026-11-16T14:00:00", "end_time": "2026-11-17T00:00:00"}
    assert _history_window(args, LISBON, NOW) == (NOW, NOW)  # start == now (Lisbon = UTC)


def test_end_of_day_24h_is_next_midnight():
    args = {"start_time": "2026-11-15T00:00:00", "end_time": "2026-11-15T24:00:00"}
    assert _history_window(args, LISBON, NOW) == (
        _utc(2026, 11, 15, 0),
        _utc(2026, 11, 16, 0),
    )
    # summer: naive is house-local (UTC+1)
    args = {"start_time": "2026-07-14T00:00:00", "end_time": "2026-07-14T24:00:00"}
    assert _history_window(args, LISBON, NOW) == (
        _utc(2026, 7, 13, 23),
        _utc(2026, 7, 14, 23),
    )
    args = {"start_time": "2026-11-15T00:00:00Z", "end_time": "2026-11-15T24:00:00+00:00"}
    assert _history_window(args, LISBON, NOW)[1] == _utc(2026, 11, 16, 0)
    # 24:30 is not valid ISO: unparseable -> hours_back fallback
    args = {"start_time": "2026-11-15T00:00:00", "end_time": "2026-11-15T24:30:00"}
    assert _history_window(args, LISBON, NOW) == (NOW - timedelta(hours=24), NOW)


def test_hours_back_only_is_today_behaviour():
    assert _history_window({"hours_back": 3}, LISBON, NOW) == (
        NOW - timedelta(hours=3),
        NOW,
    )
    assert _history_window({}, LISBON, NOW) == (NOW - timedelta(hours=24), NOW)


def test_window_is_outside_data():
    hass = SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Lisbon"))
    rows = {"light.a": [{"state": "on", "last_changed": "2026-07-14T10:00:00+00:00"}]}
    instance = mock.MagicMock()

    calls = []

    async def run_job(fn, *args):
        calls.append(args)
        return rows

    instance.async_add_executor_job = run_job
    scope = mock.MagicMock()
    args = {
        "entity_ids": ["light.a"],
        "start_time": "2026-07-14T00:00:00",
        "end_time": "2026-07-15T00:00:00",
    }
    with mock.patch.object(
        exposed_entities, "async_should_expose", lambda h, a, e: True
    ), mock.patch.object(ha_primitives, "recorder_session_scope", scope), mock.patch.object(
        ha_primitives, "get_recorder_instance", lambda h: instance
    ), mock.patch.object(
        ha_primitives.dt_util, "utcnow", lambda: NOW
    ), mock.patch.object(
        ha_primitives.recorder_history,
        "get_significant_states_with_session",
        mock.MagicMock(),
        create=True,
    ):
        result = asyncio.run(ha_primitives.query_history(hass, args))
    assert result["success"] is True
    assert result["window"] == {
        "start": "2026-07-14T00:00:00+01:00",
        "end": "2026-07-15T00:00:00+01:00",
        "time_zone": "Europe/Lisbon",
    }
    assert set(result["data"]) == {"light.a"}
    assert result["data"]["light.a"] == [
        {"state": "on", "last_changed": "2026-07-14T10:00:00+00:00"}
    ]
    # the recorder gets the computed UTC window, not just the reported one
    (call,) = calls
    assert (call[2], call[3]) == (_utc(2026, 7, 13, 23), _utc(2026, 7, 14, 23))
    assert call[4] == ["light.a"]


def test_naive_yesterday_reaches_recorder_as_utc():
    hass = SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Lisbon"))
    calls = []
    instance = mock.MagicMock()

    async def run_job(fn, *args):
        calls.append(args)
        return {}

    instance.async_add_executor_job = run_job
    args = {
        "entity_ids": ["light.a"],
        "start_time": "2026-10-25T00:00:00",
        "end_time": "2026-10-26T00:00:00",
    }
    now = _utc(2026, 11, 16, 14)
    with mock.patch.object(
        exposed_entities, "async_should_expose", lambda h, a, e: True
    ), mock.patch.object(ha_primitives, "recorder_session_scope", mock.MagicMock()), mock.patch.object(
        ha_primitives, "get_recorder_instance", lambda h: instance
    ), mock.patch.object(ha_primitives.dt_util, "utcnow", lambda: now), mock.patch.object(
        ha_primitives.recorder_history,
        "get_significant_states_with_session",
        mock.MagicMock(),
        create=True,
    ):
        asyncio.run(ha_primitives.query_history(hass, args))
    (call,) = calls
    # 2026-10-25 is the fall-back day in Lisbon: local midnight is UTC+1 -> 23:00Z
    assert call[2] == _utc(2026, 10, 24, 23)
    assert call[3] == _utc(2026, 10, 26, 0)


def test_future_window_returns_empty_data_with_now_window():
    hass = SimpleNamespace(config=SimpleNamespace(time_zone="Europe/Lisbon"))
    instance = mock.MagicMock()

    async def run_job(fn, *args):
        return {}

    instance.async_add_executor_job = run_job
    args = {
        "entity_ids": ["light.a"],
        "start_time": "2026-11-20T00:00:00",
        "end_time": "2026-11-21T00:00:00",
    }
    with mock.patch.object(
        exposed_entities, "async_should_expose", lambda h, a, e: True
    ), mock.patch.object(ha_primitives, "recorder_session_scope", mock.MagicMock()), mock.patch.object(
        ha_primitives, "get_recorder_instance", lambda h: instance
    ), mock.patch.object(ha_primitives.dt_util, "utcnow", lambda: NOW), mock.patch.object(
        ha_primitives.recorder_history,
        "get_significant_states_with_session",
        mock.MagicMock(),
        create=True,
    ):
        result = asyncio.run(ha_primitives.query_history(hass, args))
    assert result["success"] is True and result["data"] == {}
    assert result["window"]["start"] == result["window"]["end"] == "2026-11-16T14:00:00+00:00"
