"""Primitives for charts: which sensors have statistics, and their values over time.

Like ha_primitives: one HA operation each, no choices. The add-on picks the sensor,
the period and what to say about it.
"""

from __future__ import annotations

import logging
from datetime import datetime, tzinfo
from typing import Any

from homeassistant.components.conversation import DOMAIN as CONVERSATION_DOMAIN
from homeassistant.components.homeassistant.exposed_entities import async_should_expose
from homeassistant.components.recorder import history as recorder_history
from homeassistant.components.recorder import statistics as recorder_statistics
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.recorder import get_instance as get_recorder_instance
import homeassistant.util.dt as dt_util

from .ha_primitives import _error, _success
from .statistics_buckets import PERIODS, align, bucket_end, bucket_starts, time_weighted_means

_LOGGER = logging.getLogger(__name__)

# A year of hours, for energy worked out from a power sensor. Only stops a runaway query.
MAX_BUCKETS = 9000
_SHORTEST_S = {"hour": 3600, "day": 23 * 3600, "week": 167 * 3600, "month": 28 * 86400}
CLIMATE_PREFIX = "climate."
CLIMATE_ATTRIBUTE = "current_temperature"


def _exposed(hass: HomeAssistant, entity_id: str) -> bool:
    try:
        return bool(async_should_expose(hass, CONVERSATION_DOMAIN, entity_id))
    except (KeyError, ValueError):  # the exposure store is not ready yet; an external statistic
        return False


def _area_name(hass: HomeAssistant, entry: Any) -> str | None:
    area_id = entry.area_id
    if not area_id and entry.device_id:
        device = dr.async_get(hass).async_get(entry.device_id)
        area_id = device.area_id if device else None
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    return area.name if area else None


async def _energy_sources(hass: HomeAssistant) -> dict[str, list[str]]:
    """The statistic ids of HA's Energy dashboard, by what they measure."""
    ids: dict[str, list[str]] = {
        "solar": [], "grid_in": [], "grid_out": [], "battery_out": [], "battery_in": []}
    try:
        from homeassistant.components.energy.data import async_get_manager

        prefs = (await async_get_manager(hass)).data or {}
    except Exception:  # noqa: BLE001 — no Energy dashboard is a normal home
        _LOGGER.debug("No Energy dashboard preferences", exc_info=True)
        return ids

    def add(kind: str, source: dict[str, Any], key: str) -> None:
        value = source.get(key)
        if isinstance(value, str) and value not in ids[kind]:
            ids[kind].append(value)

    for source in prefs.get("energy_sources") or []:
        kind = source.get("type")
        if kind == "solar":
            add("solar", source, "stat_energy_from")
        elif kind == "battery":
            add("battery_out", source, "stat_energy_from")
            add("battery_in", source, "stat_energy_to")
        elif kind == "grid":
            # Either lists of flows or the two ids on the source itself.
            for flow in [source, *(source.get("flow_from") or [])]:
                add("grid_in", flow, "stat_energy_from")
            for flow in [source, *(source.get("flow_to") or [])]:
                add("grid_out", flow, "stat_energy_to")
    return ids


async def _readable(hass: HomeAssistant, ids: list[str], home_power: bool) -> list[str]:
    """The ids the assistant may read: exposed entities, the Energy dashboard's meters and, with
    ``home_power``, power sensors (the home's, which the Nexx API's configuration names)."""
    hidden = {i for i in ids if not _exposed(hass, i)}
    if hidden:
        hidden -= {i for found in (await _energy_sources(hass)).values() for i in found}
    if hidden and home_power:
        rows = await recorder_statistics.async_list_statistic_ids(hass, hidden)
        hidden -= {row["statistic_id"] for row in rows if row.get("unit_class") == "power"}
    if hidden:
        _LOGGER.warning("Statistics asked for %d entities that are not exposed: left out", len(hidden))
    return [i for i in ids if i not in hidden]


async def list_statistics(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """What can be charted: the exposed sensors with long-term statistics, the exposed
    climate devices (their temperature), and the Energy dashboard's sources.

    Each sensor is {id, names (friendly name and aliases), area, unit, total}. ``total``
    is true for a meter (kWh used), false for a reading (a temperature).
    """
    try:
        statistics = {
            row["statistic_id"]: row
            for row in await recorder_statistics.async_list_statistic_ids(hass)
        }
        registry = er.async_get(hass)
        sensors = []
        for state in hass.states.async_all():
            entity_id = state.entity_id
            row = statistics.get(entity_id)
            # One that is offline has no reading now, but it has a history.
            climate = entity_id.startswith(CLIMATE_PREFIX) and (
                state.state == STATE_UNAVAILABLE or state.attributes.get(CLIMATE_ATTRIBUTE) is not None
            )
            if (row is None and not climate) or not _exposed(hass, entity_id):
                continue
            entry = registry.async_get(entity_id)
            sensors.append({
                "id": entity_id,
                # An alias may be a placeholder that is not text.
                "names": [state.name, *sorted(a for a in (entry.aliases if entry else ()) if isinstance(a, str))],
                "area": _area_name(hass, entry) if entry else None,
                "unit": (
                    hass.config.units.temperature_unit if climate
                    else row.get("display_unit_of_measurement")
                ),
                "total": bool(row and row.get("has_sum")),
            })
        return _success({"sensors": sensors, "energy": await _energy_sources(hass)})
    except Exception as err:
        _LOGGER.exception("Error listing statistics")
        return _error(str(err))


def _local_time(value: Any, tz: tzinfo) -> datetime:
    when = datetime.fromisoformat(str(value))
    return when.replace(tzinfo=tz) if when.tzinfo is None else when.astimezone(tz)


def _known(values: list[float | None]) -> list[float | None] | None:
    """None for a list of only None: a wind direction has a mean and no minimum or maximum."""
    return values if any(v is not None for v in values) else None


async def _climate_series(
    hass: HomeAssistant, entity_id: str, starts: list[datetime], end: datetime
) -> dict[str, Any] | None:
    """A climate device's measured temperature, from its state history (which HA keeps
    for days, not years): climate entities have no statistics."""
    history = await get_recorder_instance(hass).async_add_executor_job(
        recorder_history.get_significant_states,
        hass, dt_util.as_utc(starts[0]), dt_util.as_utc(end), [entity_id],
    )
    changes: list[tuple[datetime, float | None]] = []
    for state in history.get(entity_id, []):
        try:
            value = float(state.attributes.get(CLIMATE_ATTRIBUTE))
        except (TypeError, ValueError):
            value = None
        changes.append((state.last_updated, value))
    means, low, high = time_weighted_means(changes, starts, end)
    if all(v is None for v in means):
        return None
    return {
        "unit": hass.config.units.temperature_unit, "total": False,
        "values": means, "min": low, "max": high,
    }


async def query_statistics(
    hass: HomeAssistant, tool_args: dict[str, Any], ha_token: str = ""
) -> dict[str, Any]:
    """Values over time for some of the ids that ``list_statistics`` returns. An id the
    assistant may not read is left out, like one with no data.

    Args (in tool_args):
        ids: statistic ids or climate entity ids
        start, end: ISO times; without an offset they are the home's local time. ``end``
            is not included, and is at most now.
        period: "hour", "day", "week" or "month"
        units: optional {unit class: unit}, e.g. {"energy": "kWh"}
        home_power: the ids are the home's power sensors, which need not be exposed

    Returns every interval's start in local time (``starts``) and per id ``values``
    (a meter's change or a reading's mean), ``min`` and ``max``, with None where nothing
    was recorded. ``partial`` says the last interval is not over yet. An id with no data
    is left out of ``series``.
    """
    ids = [i for i in tool_args.get("ids") or [] if isinstance(i, str)]
    period = tool_args.get("period", "day")
    if not ids:
        return _error("ids is required")
    if period not in PERIODS:
        return _error(f"period must be one of {', '.join(PERIODS)}")

    tz = dt_util.DEFAULT_TIME_ZONE
    now = dt_util.now()
    try:
        start = _local_time(tool_args.get("start"), tz)
        end = _local_time(tool_args["end"], tz) if tool_args.get("end") else now
        # In seconds: two times of one zone are compared by the clock, which goes back in October.
        end = min(end, now, key=datetime.timestamp)
        seconds = end.timestamp() - start.timestamp()
    except (ValueError, OverflowError):
        return _error("start and end must be ISO times, e.g. 2026-12-01T00:00")
    if seconds <= 0:
        return _error("start must be before end and in the past")
    if seconds / _SHORTEST_S[period] > MAX_BUCKETS:
        return _error("too many intervals: use a longer period")
    starts = bucket_starts(start, end, period, tz)

    try:
        series: dict[str, dict[str, Any]] = {}
        ids = await _readable(hass, ids, tool_args.get("home_power") is True)
        statistic_ids = {i for i in ids if not i.startswith(CLIMATE_PREFIX)}
        if statistic_ids:
            series = await _recorded_series(
                hass, statistic_ids, starts, end, period, tool_args.get("units") or None)
        for entity_id in ids:
            if entity_id.startswith(CLIMATE_PREFIX):
                found = await _climate_series(hass, entity_id, starts, end)
                if found:
                    series[entity_id] = found
    except Exception as err:
        _LOGGER.exception("Error querying statistics")
        return _error(str(err))

    partial = bucket_end(starts[-1], period, tz).timestamp() > now.timestamp()
    if partial and series and len(starts) > 1 and all(s["values"][-1] is None for s in series.values()):
        # The recorder writes an hour when it is over, so the current one is never there.
        starts, partial = starts[:-1], False
        for found in series.values():
            for key in ("values", "min", "max"):
                found[key] = found[key] and found[key][:-1]  # a meter has no min and max
    return _success({
        "period": period,
        "starts": [s.isoformat() for s in starts],
        "partial": partial,
        "series": series,
    })


async def _recorded_series(
    hass: HomeAssistant, statistic_ids: set[str], starts: list[datetime], end: datetime,
    period: str, units: dict[str, str] | None,
) -> dict[str, dict[str, Any]]:
    known = {
        row["statistic_id"]: row
        for row in await recorder_statistics.async_list_statistic_ids(hass, statistic_ids)
    }
    # HA rounds the end up to a whole day/week/month, so the last start is enough: asking
    # until midnight of the 17th would add the 17th.
    until = end if period == "hour" else starts[-1]
    rows = await get_recorder_instance(hass).async_add_executor_job(
        recorder_statistics.statistics_during_period,
        hass, dt_util.as_utc(starts[0]), dt_util.as_utc(until), statistic_ids, period, units,
        {"change", "mean", "min", "max"},
    )
    series = {}
    for statistic_id, found in rows.items():
        meta = known.get(statistic_id) or {}
        total = bool(meta.get("has_sum"))
        values = align(found, starts, "change" if total else "mean")
        if all(v is None for v in values):
            continue

        unit = (units or {}).get(meta.get("unit_class") or "") or meta.get("display_unit_of_measurement")
        series[statistic_id] = {
            "unit": unit,
            "total": total,
            "values": values,
            "min": None if total else _known(align(found, starts, "min")),
            "max": None if total else _known(align(found, starts, "max")),
        }
    return series
