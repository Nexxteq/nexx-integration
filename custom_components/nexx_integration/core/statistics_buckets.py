"""The time intervals of a chart, in the home's time, and one value for each.

No Home Assistant imports, so it can be tested alone.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Any

PERIODS = ("hour", "day", "week", "month")


def _floor(when: datetime, period: str, tz: tzinfo) -> datetime:
    if period == "hour":
        # The recorder's hours are UTC hours: :30 in a half-hour time zone.
        return when.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0).astimezone(tz)
    day = when.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    if period == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if period == "month" else day


def _next(start: datetime, period: str, tz: tzinfo) -> datetime:
    if period == "hour":
        return (start.astimezone(timezone.utc) + timedelta(hours=1)).astimezone(tz)
    if period == "month":
        return (start + timedelta(days=32)).replace(day=1)
    # Same tzinfo, so this is calendar time: midnight stays midnight when the clock changes.
    return start + timedelta(days=7 if period == "week" else 1)


def bucket_end(start: datetime, period: str, tz: tzinfo) -> datetime:
    """When the interval that begins at ``start`` is over."""
    return _next(start, period, tz)


def bucket_starts(start: datetime, end: datetime, period: str, tz: tzinfo) -> list[datetime]:
    """The start of every interval that touches [start, end), in local time."""
    starts: list[datetime] = []
    current = _floor(start, period, tz)
    while current.timestamp() < end.timestamp():
        starts.append(current)
        current = _next(current, period, tz)
    return starts


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


def align(rows: Iterable[dict[str, Any]], starts: list[datetime], field: str) -> list[float | None]:
    """``field`` of the recorder's rows, one per interval. None where there is no row."""
    by_start = {round(row["start"]): _number(row.get(field)) for row in rows}
    return [by_start.get(round(start.timestamp())) for start in starts]


def time_weighted_means(
    changes: list[tuple[datetime, float | None]], starts: list[datetime], end: datetime
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """(means, minimums, maximums) per interval of a value that holds until its next change.

    ``changes`` is in time order; None means the value was not known from then on.
    """
    edges = [s.timestamp() for s in starts] + [end.timestamp()]
    total = [0.0] * len(starts)
    known = [0.0] * len(starts)
    low: list[float | None] = [None] * len(starts)
    high: list[float | None] = [None] * len(starts)
    first = 0  # changes are in order, so earlier intervals never come back
    for index, (when, value) in enumerate(changes):
        begin = when.timestamp()
        until = changes[index + 1][0].timestamp() if index + 1 < len(changes) else edges[-1]
        while first < len(starts) and edges[first + 1] <= begin:
            first += 1
        if value is None:
            continue
        for i in range(first, len(starts)):
            if edges[i] >= until:
                break
            seconds = min(until, edges[i + 1]) - max(begin, edges[i])
            if seconds <= 0:
                continue
            total[i] += value * seconds
            known[i] += seconds
            low[i] = value if low[i] is None else min(low[i], value)
            high[i] = value if high[i] is None else max(high[i], value)
    means = [round(t / k, 4) if k else None for t, k in zip(total, known)]
    return means, low, high
