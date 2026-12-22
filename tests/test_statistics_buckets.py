"""core/statistics_buckets.py: the time intervals of a chart and one value for each."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import ha_stubs
import pytest

ha_stubs.install()

from core.statistics_buckets import (  # noqa: E402
    align,
    bucket_starts,
    time_weighted_means,
)

LISBON = ZoneInfo("Europe/Lisbon")


def at(*args, tz=LISBON):
    return datetime(*args, tzinfo=tz)


def iso(starts):
    return [s.isoformat() for s in starts]


# ── the intervals ──

def test_days_start_at_local_midnight():
    starts = bucket_starts(at(2026, 12, 15, 10, 30), at(2026, 12, 17, 16), "day", LISBON)
    assert iso(starts) == [
        "2026-12-15T00:00:00+00:00", "2026-12-16T00:00:00+00:00", "2026-12-17T00:00:00+00:00"]


def test_the_end_is_not_included():
    # "Until the 17th at 00:00" has no 17th in it.
    assert len(bucket_starts(at(2026, 12, 15), at(2026, 12, 17), "day", LISBON)) == 2
    assert len(bucket_starts(at(2026, 12, 15), at(2026, 12, 15, 3), "hour", LISBON)) == 3


@pytest.mark.parametrize(("day", "hours"), [((2026, 10, 25), 25), ((2026, 3, 29), 23), ((2026, 12, 1), 24)])
def test_a_day_has_its_real_hours_when_the_clock_changes(day, hours):
    start = at(*day)
    starts = bucket_starts(start, at(*(start + timedelta(days=1)).timetuple()[:3]), "hour", LISBON)
    assert len(starts) == hours
    assert len({s.timestamp() for s in starts}) == hours


def test_days_stay_at_midnight_when_the_clock_changes():
    starts = bucket_starts(at(2026, 10, 24), at(2026, 10, 28), "day", LISBON)
    assert iso(starts) == [
        "2026-10-24T00:00:00+01:00", "2026-10-25T00:00:00+01:00",
        "2026-10-26T00:00:00+00:00", "2026-10-27T00:00:00+00:00"]


def test_hours_follow_the_recorder_in_a_half_hour_time_zone():
    # HA keeps hourly statistics on the UTC hour, which is :30 in India.
    india = ZoneInfo("Asia/Kolkata")
    starts = bucket_starts(at(2026, 12, 1, 10, 0, tz=india), at(2026, 12, 1, 12, 0, tz=india), "hour", india)
    assert iso(starts) == [
        "2026-12-01T09:30:00+05:30", "2026-12-01T10:30:00+05:30", "2026-12-01T11:30:00+05:30"]


def test_weeks_start_on_monday_and_months_on_the_first():
    assert iso(bucket_starts(at(2026, 12, 3), at(2026, 12, 15), "week", LISBON)) == [
        "2026-11-30T00:00:00+00:00", "2026-12-07T00:00:00+00:00", "2026-12-14T00:00:00+00:00"]
    assert iso(bucket_starts(at(2026, 11, 20), at(2027, 1, 2), "month", LISBON)) == [
        "2026-11-01T00:00:00+00:00", "2026-12-01T00:00:00+00:00", "2027-01-01T00:00:00+00:00"]


# ── one value for each ──

def test_a_missing_interval_is_none_and_not_zero():
    starts = bucket_starts(at(2026, 12, 14), at(2026, 12, 17), "day", LISBON)
    rows = [{"start": starts[0].timestamp(), "change": 4.5}, {"start": starts[2].timestamp(), "change": 0}]
    assert align(rows, starts, "change") == [4.5, None, 0.0]


def test_rows_outside_the_intervals_and_bad_numbers_are_left_out():
    starts = bucket_starts(at(2026, 12, 14), at(2026, 12, 16), "day", LISBON)
    rows = [
        {"start": starts[0].timestamp() - 86400, "mean": 9},
        {"start": starts[0].timestamp(), "mean": float("nan")},
        {"start": starts[1].timestamp(), "mean": None},
    ]
    assert align(rows, starts, "mean") == [None, None]


def test_the_mean_of_a_state_counts_how_long_it_lasted():
    utc = timezone.utc
    start = datetime(2026, 12, 14, 10, tzinfo=utc)
    starts = [start, start + timedelta(hours=1), start + timedelta(hours=2)]
    changes = [
        (start - timedelta(hours=5), 20.0),            # still true when the first hour starts
        (start + timedelta(minutes=45), 24.0),         # 45 min at 20, 15 min at 24
        (start + timedelta(hours=1, minutes=30), None),  # unavailable: that half hour counts for nothing
    ]
    means, lows, highs = time_weighted_means(changes, starts, start + timedelta(hours=3))
    assert means == [21.0, 24.0, None]
    assert lows == [20.0, 24.0, None]
    assert highs == [24.0, 24.0, None]


def test_nothing_is_known_before_the_first_state():
    utc = timezone.utc
    start = datetime(2026, 12, 14, 10, tzinfo=utc)
    starts = [start, start + timedelta(hours=1)]
    means, _, _ = time_weighted_means([(start + timedelta(hours=1), 19.5)], starts, start + timedelta(hours=2))
    assert means == [None, 19.5]
