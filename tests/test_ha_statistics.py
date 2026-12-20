"""The two chart primitives, against a small stand-in for Home Assistant."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import ha_stubs
import pytest

ha_stubs.install()

from core import ha_statistics as hs  # noqa: E402

LISBON = ZoneInfo("Europe/Lisbon")
NOW = datetime(2026, 12, 17, 16, 20, tzinfo=LISBON)


def meta(statistic_id, unit, unit_class, total=False):
    return {"statistic_id": statistic_id, "display_unit_of_measurement": unit,
            "unit_class": unit_class, "has_sum": total}


STATISTICS = [
    meta("sensor.kitchen_temp", "°C", "temperature"),
    meta("sensor.oven_energy", "Wh", "energy", total=True),
    meta("sensor.hidden", "W", "power"),
    meta("sensor.hidden_temp", "°C", "temperature"),
    meta("sensor.hidden_meter", "kWh", "energy"),
    meta("external:tariff", "EUR", None),
]


def state(entity_id, name, value="on", **attributes):
    return NS(entity_id=entity_id, name=name, state=value, attributes=attributes)


@pytest.fixture
def home(monkeypatch):
    calls = []
    home = NS(rows={}, history={}, prefs={}, calls=calls)
    states = [
        state("sensor.kitchen_temp", "Temperatura da cozinha"),
        state("sensor.oven_energy", "Forno"),
        state("sensor.hidden", "Segredo"),
        state("climate.sala", "Sala", current_temperature=21.5),
        state("climate.sem_leitura", "Garagem", current_temperature=None),
        state("climate.offline", "Escritório", "unavailable"),
        state("light.sala", "Luz da sala"),
    ]
    entries = {
        "sensor.kitchen_temp": NS(aliases={"Termómetro", object()}, area_id="kitchen", device_id=None),
        "climate.sala": NS(aliases=set(), area_id=None, device_id="d1"),
    }

    async def list_ids(hass, statistic_ids=None, statistic_type=None):
        return [m for m in STATISTICS if statistic_ids is None or m["statistic_id"] in statistic_ids]

    def during_period(hass, start, end, ids, period, units, types):
        calls.append({"start": start, "end": end, "ids": ids, "period": period, "units": units})
        return {k: v for k, v in home.rows.items() if k in ids}

    async def run(fn, *args):
        return fn(*args)

    monkeypatch.setattr(hs.recorder_statistics, "async_list_statistic_ids", list_ids)
    monkeypatch.setattr(hs.recorder_statistics, "statistics_during_period", during_period)
    monkeypatch.setattr(hs.recorder_history, "get_significant_states", lambda *a: home.history)
    monkeypatch.setattr(hs, "get_recorder_instance", lambda hass: NS(async_add_executor_job=run))
    monkeypatch.setattr(hs, "async_should_expose", lambda hass, assistant, e: e != "sensor.hidden")
    monkeypatch.setattr(hs, "er", NS(async_get=lambda hass: NS(async_get=entries.get)))
    monkeypatch.setattr(hs, "dr", NS(async_get=lambda hass: NS(async_get={"d1": NS(area_id="living")}.get)))
    monkeypatch.setattr(hs, "ar", NS(async_get=lambda hass: NS(
        async_get_area={"kitchen": NS(name="Cozinha"), "living": NS(name="Sala")}.get)))
    monkeypatch.setattr(hs, "dt_util", NS(
        DEFAULT_TIME_ZONE=LISBON, now=lambda: NOW, as_utc=lambda d: d.astimezone(timezone.utc)))

    async def energy(hass):
        return home.prefs
    home.energy = energy
    home.hass = NS(states=NS(async_all=lambda: states),
                   config=NS(units=NS(temperature_unit="°C")))
    return home


def row(*date, **values):
    return {"start": datetime(*date, tzinfo=LISBON).timestamp(), **values}


async def query(home, **args):
    return await hs.query_statistics(home.hass, {"start": "2026-12-15T00:00", "period": "day", **args})


# ── what can be charted ──

@pytest.mark.asyncio
async def test_lists_exposed_sensors_with_statistics_and_climates_with_a_reading(home):
    result = await hs.list_statistics(home.hass, {})
    assert result["success"]
    assert result["data"]["sensors"] == [
        {"id": "sensor.kitchen_temp", "names": ["Temperatura da cozinha", "Termómetro"],
         "area": "Cozinha", "unit": "°C", "total": False},
        {"id": "sensor.oven_energy", "names": ["Forno"], "area": None, "unit": "Wh", "total": True},
        {"id": "climate.sala", "names": ["Sala"], "area": "Sala", "unit": "°C", "total": False},
        # no reading now, but it has a history
        {"id": "climate.offline", "names": ["Escritório"], "area": None, "unit": "°C", "total": False},
    ]


@pytest.mark.asyncio
async def test_energy_sources_in_both_shapes_of_the_grid(home, monkeypatch):
    import sys
    import types

    prefs = {"energy_sources": [
        {"type": "solar", "stat_energy_from": "sensor.pv"},
        {"type": "grid", "flow_from": [{"stat_energy_from": "sensor.day"}, {"stat_energy_from": "sensor.night"}],
         "flow_to": [{"stat_energy_to": "sensor.sold"}]},
        {"type": "grid", "stat_energy_from": "sensor.meter2", "stat_energy_to": None},
        {"type": "battery", "stat_energy_from": "sensor.out", "stat_energy_to": "sensor.in"},
        {"type": "gas", "stat_energy_from": "sensor.gas"},
    ]}
    data = types.ModuleType("homeassistant.components.energy.data")

    async def manager(hass):
        return NS(data=prefs)
    data.async_get_manager = manager
    monkeypatch.setitem(sys.modules, "homeassistant.components.energy", types.ModuleType("energy"))
    monkeypatch.setitem(sys.modules, "homeassistant.components.energy.data", data)

    result = await hs.list_statistics(home.hass, {})
    assert result["data"]["energy"] == {
        "solar": ["sensor.pv"], "grid_in": ["sensor.day", "sensor.night", "sensor.meter2"],
        "grid_out": ["sensor.sold"], "battery_out": ["sensor.out"], "battery_in": ["sensor.in"]}


@pytest.mark.asyncio
async def test_a_home_with_no_energy_dashboard(home):
    result = await hs.list_statistics(home.hass, {})
    assert not any(result["data"]["energy"].values())


# ── values over time ──

@pytest.mark.asyncio
async def test_a_meter_gives_its_change_per_day_and_today_is_partial(home):
    home.rows = {"sensor.oven_energy": [
        row(2026, 12, 15, change=1.5, sum=100), row(2026, 12, 17, change=0.25, sum=102)]}
    data = (await query(home, ids=["sensor.oven_energy"], units={"energy": "kWh"}))["data"]
    assert data["starts"] == [
        "2026-12-15T00:00:00+00:00", "2026-12-16T00:00:00+00:00", "2026-12-17T00:00:00+00:00"]
    assert data["partial"] is True
    assert data["series"] == {"sensor.oven_energy": {
        "unit": "kWh", "total": True, "values": [1.5, None, 0.25], "min": None, "max": None}}


@pytest.mark.asyncio
async def test_a_day_that_is_over_is_not_partial_and_the_next_one_is_not_asked_for(home):
    home.rows = {"sensor.oven_energy": [row(2026, 12, 15, change=1), row(2026, 12, 16, change=2)]}
    data = (await query(home, ids=["sensor.oven_energy"], end="2026-12-17T00:00"))["data"]
    assert data["partial"] is False
    assert data["series"]["sensor.oven_energy"]["values"] == [1, 2]
    # HA rounds the end up to a whole day.
    assert home.calls[0]["end"] == datetime(2026, 12, 16, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_a_reading_gives_mean_minimum_and_maximum(home):
    home.rows = {"sensor.kitchen_temp": [row(2026, 12, 15, mean=20, min=-1, max=22.5)]}
    data = (await query(home, ids=["sensor.kitchen_temp"], end="2026-12-16"))["data"]
    assert data["series"]["sensor.kitchen_temp"] == {
        "unit": "°C", "total": False, "values": [20], "min": [-1], "max": [22.5]}


@pytest.mark.asyncio
async def test_the_hour_that_is_running_is_left_out_when_it_has_no_value(home):
    home.rows = {"sensor.kitchen_temp": [row(2026, 12, 17, 14, mean=20), row(2026, 12, 17, 15, mean=21)]}
    data = (await query(home, ids=["sensor.kitchen_temp"], start="2026-12-17T14:00", period="hour"))["data"]
    assert [s[11:16] for s in data["starts"]] == ["14:00", "15:00"]
    assert data["partial"] is False
    assert data["series"]["sensor.kitchen_temp"]["values"] == [20, 21]


@pytest.mark.parametrize(("args", "rows", "starts"), [
    ({"start": "2026-12-17T14:00", "period": "hour"}, [row(2026, 12, 17, 14, change=1), row(2026, 12, 17, 15, change=2)],
     ["2026-12-17T14:00", "2026-12-17T15:00"]),
    ({"start": "2026-12-15"}, [row(2026, 12, 15, change=1), row(2026, 12, 16, change=2)],  # just after midnight
     ["2026-12-15T00:00", "2026-12-16T00:00"]),
])
@pytest.mark.asyncio
async def test_a_meter_leaves_out_the_interval_that_is_running_too(home, args, rows, starts):
    """"How much did the oven use today?": a meter has no minimum and maximum."""
    home.rows = {"sensor.oven_energy": rows}
    data = (await query(home, ids=["sensor.oven_energy"], **args))["data"]
    assert [s[:16] for s in data["starts"]] == starts
    assert data["series"]["sensor.oven_energy"] == {
        "unit": "Wh", "total": True, "values": [1, 2], "min": None, "max": None}


@pytest.mark.asyncio
async def test_a_reading_with_only_a_mean(home):
    """Home Assistant keeps no minimum and maximum of a wind direction."""
    home.rows = {"sensor.kitchen_temp": [row(2026, 12, 15, mean=90), row(2026, 12, 16, mean=180)]}
    series = (await query(home, ids=["sensor.kitchen_temp"], end="2026-12-17"))["data"]["series"]["sensor.kitchen_temp"]
    assert series["values"] == [90, 180]
    assert series["min"] is None and series["max"] is None


@pytest.mark.asyncio
async def test_the_hour_that_happens_twice_when_summer_time_ends(home, monkeypatch):
    """At 01:30 in winter time the clock shows a time that is before the end of the first 01:00 hour."""
    now = datetime(2026, 10, 25, 1, 30, tzinfo=LISBON, fold=1)
    monkeypatch.setattr(hs.dt_util, "now", lambda: now)
    hour = datetime(2026, 10, 25, 1, tzinfo=LISBON)  # the first one
    home.rows = {"sensor.kitchen_temp": [{"start": hour.timestamp() - 3600, "mean": 19}, {"start": hour.timestamp(), "mean": 20}]}
    data = (await query(home, ids=["sensor.kitchen_temp"], start="2026-10-25T00:00", period="hour"))["data"]
    assert data["series"]["sensor.kitchen_temp"]["values"] == [19, 20]  # the second one is running: left out
    data = (await query(home, ids=["sensor.kitchen_temp"], start="2026-10-25T01:40", period="hour"))
    assert data["success"]  # 01:40 in summer time is past


@pytest.mark.parametrize("args", [
    {"start": "1970-01-01", "period": "hour"}, {"start": "0001-01-01", "period": "day"},
    {"start": "0001-01-01T00:00+05:00"}, {"start": "0001-01-01", "period": "month"},
])
@pytest.mark.asyncio
async def test_a_runaway_range_is_refused_before_its_intervals_are_counted(home, monkeypatch, args):
    """Half a million hours held Home Assistant's event loop for a second."""
    monkeypatch.setattr(hs, "bucket_starts", lambda *a: pytest.fail("built the intervals"))
    result = await query(home, ids=["sensor.kitchen_temp"], **args)
    assert result["success"] is False and result["error"]


# ── only what the assistant may read ──

@pytest.mark.asyncio
async def test_a_sensor_that_is_not_exposed_is_left_out(home):
    home.rows = {i: [row(2026, 12, 15, mean=20)] for i in ("sensor.hidden", "sensor.kitchen_temp")}
    data = (await query(home, ids=["sensor.hidden", "sensor.kitchen_temp"]))["data"]
    assert list(data["series"]) == ["sensor.kitchen_temp"]


@pytest.mark.parametrize("statistic_id", ["sensor.hidden_meter", "external:tariff"])
@pytest.mark.asyncio
async def test_the_meters_of_the_energy_dashboard_need_not_be_exposed(home, monkeypatch, statistic_id):
    async def sources(hass):
        return {"grid_in": [statistic_id], "solar": []}
    monkeypatch.setattr(hs, "_energy_sources", sources)

    def exposed(hass, assistant, entity_id):
        if "." not in entity_id:
            raise ValueError("Invalid entity ID")  # an external statistic, as Home Assistant does
        return False
    monkeypatch.setattr(hs, "async_should_expose", exposed)
    home.rows = {statistic_id: [row(2026, 12, 15, mean=3)]}
    assert statistic_id in (await query(home, ids=[statistic_id]))["data"]["series"]


@pytest.mark.parametrize(("statistic_id", "home_power", "given"), [
    ("sensor.hidden", True, True),          # watts
    ("sensor.hidden", False, False),
    ("sensor.hidden_temp", True, False),    # the flag opens nothing else
])
@pytest.mark.asyncio
async def test_the_homes_power_sensor_need_not_be_exposed(home, monkeypatch, statistic_id, home_power, given):
    monkeypatch.setattr(hs, "async_should_expose", lambda *a: False)
    home.rows = {statistic_id: [row(2026, 12, 15, mean=3)]}
    data = (await query(home, ids=[statistic_id], home_power=home_power))["data"]
    assert (statistic_id in data["series"]) is given


@pytest.mark.asyncio
async def test_a_climate_uses_its_history(home):
    def seen(hour, value):
        return NS(last_updated=datetime(2026, 12, 17, hour, tzinfo=LISBON), attributes={"current_temperature": value})
    home.history = {"climate.sala": [seen(12, 20), seen(13, "unknown"), seen(14, 22)]}
    data = (await query(home, ids=["climate.sala"], start="2026-12-17T12:00", period="hour"))["data"]
    assert data["series"]["climate.sala"]["values"] == [20, None, 22, 22, 22]
    assert data["series"]["climate.sala"]["unit"] == "°C"
    assert data["partial"] is True
    assert home.calls == []  # it has no statistics to ask for


@pytest.mark.asyncio
async def test_an_id_with_no_data_is_left_out(home):
    home.rows = {"sensor.kitchen_temp": [row(2026, 12, 1, mean=20)]}
    data = (await query(home, ids=["sensor.kitchen_temp", "climate.sala"]))["data"]
    assert data["series"] == {}
    assert len(data["starts"]) == 3  # still the days that were asked for


@pytest.mark.parametrize("args", [
    {"ids": []},
    {"ids": ["sensor.a"], "period": "minute"},
    {"ids": ["sensor.a"], "start": "last week"},
    {"ids": ["sensor.a"], "start": None},
    {"ids": ["sensor.a"], "start": "2027-01-01"},                           # in the future
    {"ids": ["sensor.a"], "start": "2026-12-10", "end": "2026-12-09"},
    {"ids": ["sensor.a"], "start": "2025-11-01", "period": "hour"},          # 9,900 points
])
@pytest.mark.asyncio
async def test_bad_requests_are_errors_and_never_reach_the_database(home, args):
    result = await query(home, **args)
    assert result["success"] is False and result["error"]
    assert home.calls == []


@pytest.mark.asyncio
async def test_times_with_an_offset_are_read_in_the_homes_time(home):
    await query(home, ids=["sensor.kitchen_temp"], start="2026-12-15T23:30:00-05:00")
    assert home.calls[0]["start"] == datetime(2026, 12, 16, tzinfo=timezone.utc)
    assert NOW - home.calls[0]["end"] < timedelta(days=1)
