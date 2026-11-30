"""Octopus Energy Italy provider adapter: consumption history for the Energy dashboard statistics."""

import logging
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from aiohttp import ClientConnectionError

from custom_components.bill_pulse.models import Granularity, Reading, Utility
from custom_components.bill_pulse.providers.base import ProviderAuthError, ProviderError

from .octopus_helpers import install, kraken_error, load, make_provider

ROME = ZoneInfo("Europe/Rome")
NOW = "2026-11-29 12:00:00+00:00"


@pytest.fixture
async def octo(hass, aioclient_mock, freezer):
    freezer.move_to(NOW)
    kraken = install(aioclient_mock)
    kraken.gas_readings = [load("gas_readings_history.json")]
    kraken.measurements = [load("measurements_ee_history.json")]
    provider = make_provider(hass)
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    kraken.calls.clear()
    return provider, kraken, supplies


def midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, ROME)


def calls(kraken, kind):
    return [v for k, v in kraken.calls if k == kind]


def gas_edges(data):
    return data["data"]["gasMeterReadings"]["edges"]


def ee_edges(data):
    return data["data"]["property"]["measurements"]["edges"]


def summary(readings: list[Reading]) -> list[tuple[date, float]]:
    return [(r.start.astimezone(ROME).date(), r.value) for r in readings]


def gas_node(day: str, value: str, kind: str = "ACTUAL") -> dict:
    return {"node": {"readingDate": day, "readingType": kind, "consumptionValue": value}}


def gas_response(*nodes) -> dict:
    return {"data": {"gasMeterReadings": {"edges": list(nodes)}}}


# --- gas ----------------------------------------------------------------------------


async def test_gas_history_is_the_intervals_between_consecutive_actual_readings(octo):
    # Review Focus 5: the estimated reading of Dec 2025 drops the two intervals
    # around it, the replaced meter (Apr 2026) drops the interval across it.
    provider, kraken, supplies = octo
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)

    assert summary(readings) == [
        (date(2025, 11, 1), 20.0),
        (date(2026, 2, 1), 45.0),
        (date(2026, 3, 1), 35.0),
        (date(2026, 5, 1), 15.0),
        (date(2026, 6, 1), 7.0),
        (date(2026, 7, 1), 6.0),
        (date(2026, 8, 1), 6.0),
        (date(2026, 9, 1), 8.5),
        (date(2026, 10, 1), 17.5),
    ]
    # Month-end readings: one row at local midnight of the day after the
    # earlier reading, i.e. the 1st of the consumed month (Review Focus 2).
    assert all(r.start == midnight(r.start.astimezone(ROME).date()) for r in readings)
    assert {r.granularity for r in readings} == {Granularity.MONTH}
    assert calls(kraken, "gas_readings") == [
        {"accountNumber": "A-00000000", "pdr": "00880000000000", "dateFrom": "2025-10-25", "first": 13}]


async def test_gas_history_resumes_after_the_last_written_hour(octo):
    provider, kraken, supplies = octo
    after = midnight(date(2026, 8, 1)).astimezone(UTC)  # interval Jul 31 -> Aug 31 written
    readings = await provider.async_fetch_history(supplies[Utility.GAS], after)

    assert summary(readings) == [(date(2026, 9, 1), 8.5), (date(2026, 10, 1), 17.5)]
    # The reading opening the next interval (Aug 31) is still asked for.
    assert calls(kraken, "gas_readings") == [
        {"accountNumber": "A-00000000", "pdr": "00880000000000", "dateFrom": "2026-07-31", "first": 13}]


async def test_gas_interval_starts_on_the_local_day_after_the_earlier_reading_across_clock_changes(octo):
    # Review Focus 2: the 1st of the month in Rome, +01:00 or +02:00 as it falls.
    provider, kraken, supplies = octo
    kraken.gas_readings = [gas_response(
        gas_node("2026-11-30", "40"),
        gas_node("2026-10-31", "30"),
        gas_node("2026-10-24", "25"),  # the clock goes back on Sunday 25 October
        gas_node("2026-03-31", "20"),  # the clock went forward on 29 March
        gas_node("2026-02-28", "10"),
    )]
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert [(r.start.astimezone(UTC), r.value) for r in readings] == [
        (datetime(2026, 2, 28, 23, tzinfo=UTC), 10.0),  # 1 March 00:00+01:00
        (datetime(2026, 3, 31, 22, tzinfo=UTC), 5.0),  # 1 April 00:00+02:00
        (datetime(2026, 10, 24, 22, tzinfo=UTC), 5.0),  # 25 October 00:00+02:00
        (datetime(2026, 10, 31, 23, tzinfo=UTC), 10.0),  # 1 November 00:00+01:00
    ]


async def test_gas_history_order_does_not_depend_on_the_response(octo):
    provider, kraken, supplies = octo
    data = load("gas_readings_history.json")
    gas_edges(data)[:] = gas_edges(data)[::2] + gas_edges(data)[1::2]
    kraken.gas_readings = [data]
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert [r.start for r in readings] == sorted(r.start for r in readings)
    assert len(readings) == 9


@pytest.mark.parametrize("dirty", [None, "", "NaN", "inf", "-3", "abc"])
async def test_gas_dirty_reading_drops_both_intervals_around_it(octo, dirty):
    # Review Focus 5: null, NaN, negative values are never imported.
    provider, kraken, supplies = octo
    data = load("gas_readings_history.json")
    node = next(e["node"] for e in gas_edges(data) if e["node"]["readingDate"] == "2026-07-31")
    node["consumptionValue"] = dirty
    kraken.gas_readings = [data]
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    starts = [d for d, _ in summary(readings)]
    assert date(2026, 7, 1) not in starts and date(2026, 8, 1) not in starts
    assert date(2026, 6, 1) in starts and date(2026, 9, 1) in starts


async def test_gas_reading_without_a_date_is_ignored(octo):
    provider, kraken, supplies = octo
    data = load("gas_readings_history.json")
    gas_edges(data).append({"node": {"readingDate": None, "readingType": "ACTUAL", "consumptionValue": "1"}})
    gas_edges(data).append({"node": "junk"})
    kraken.gas_readings = [data]
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert len(readings) == 9


@pytest.mark.parametrize("payload", [
    {"data": {"gasMeterReadings": {"edges": []}}},
    {"data": {"gasMeterReadings": None}},
])
async def test_gas_without_readings_gives_nothing(octo, payload):
    provider, kraken, supplies = octo
    kraken.gas_readings = [payload]
    assert await provider.async_fetch_history(supplies[Utility.GAS], None) == []


@pytest.mark.parametrize("tail", [
    [gas_node("2026-09-30", "110"), gas_node("2026-09-30", "110")],
    [gas_node("2026-09-30", "112"), gas_node("2026-09-30", "110")],
], ids=["same value", "different values"])
async def test_same_date_readings_are_never_counted_twice_across_calls(octo, tail):
    # Duplicated latest reading: the next call (one more reading) resumes from
    # `after` as the importer does; the total never exceeds the meter's advance.
    provider, kraken, supplies = octo
    gas = supplies[Utility.GAS]
    kraken.gas_readings = [gas_response(*tail, gas_node("2026-08-31", "100"))]
    first = await provider.async_fetch_history(gas, None)
    after = max(r.start for r in first).astimezone(UTC) if first else None
    kraken.gas_readings = [gas_response(gas_node("2026-10-31", "130"), *tail, gas_node("2026-08-31", "100"))]
    second = [r for r in await provider.async_fetch_history(gas, after) if after is None or r.start > after]

    if tail[0]["node"]["consumptionValue"] == tail[1]["node"]["consumptionValue"]:
        # Identical duplicate: one reading, nothing lost.
        assert summary(first) == [(date(2026, 9, 1), 10.0)]
        assert summary(second) == [(date(2026, 10, 1), 20.0)]
    else:
        # Conflicting duplicate: both intervals around it stay a gap.
        assert first == [] and second == []


@pytest.mark.parametrize("order", [("ACTUAL", "ESTIMATED"), ("ESTIMATED", "ACTUAL")])
async def test_same_date_actual_and_estimated_is_a_gap_whatever_the_order(octo, order):
    provider, kraken, supplies = octo
    kraken.gas_readings = [gas_response(
        gas_node("2026-10-31", "130"),
        gas_node("2026-09-30", "110", order[0]),
        gas_node("2026-09-30", "110", order[1]),
        gas_node("2026-08-31", "100"),
        gas_node("2026-07-31", "95"),
    )]
    readings = await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert summary(readings) == [(date(2026, 8, 1), 5.0)]


async def test_full_gas_answer_is_logged_with_its_count_only(octo, caplog):
    provider, kraken, supplies = octo
    caplog.set_level(logging.DEBUG)
    await provider.async_fetch_history(supplies[Utility.GAS], None)
    messages = [r.getMessage() for r in caplog.records if "history" in r.getMessage()]
    assert messages == ["Octopus: gas history answer is full (13 readings), older readings not asked"]

    caplog.clear()
    kraken.gas_readings = [load("gas_readings.json")]
    await provider.async_fetch_history(supplies[Utility.GAS], None)
    assert not [r for r in caplog.records if "history" in r.getMessage()]


# --- electricity (closed supply) -------------------------------------------------------


async def test_electricity_history_is_daily_differences_of_cumulative_measurements(octo):
    provider, kraken, supplies = octo
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)

    assert summary(readings) == [
        (date(2026, 10, 20), 5.5),
        (date(2026, 10, 21), 5.5),
        (date(2026, 10, 22), 7.25),
        (date(2026, 10, 23), 3.75),
        (date(2026, 10, 24), 8.125),
        (date(2026, 10, 25), 5.875),  # 25-hour day: one row at its local midnight
        # Oct 26 -> 27: meter reset, dropped.
        (date(2026, 10, 27), 5.5),
    ]
    assert [r.start.astimezone(UTC).hour for r in readings] == [22, 22, 22, 22, 22, 22, 23]
    assert all(r.start == midnight(r.start.astimezone(ROME).date()) for r in readings)
    assert {r.granularity for r in readings} == {Granularity.DAY}
    assert calls(kraken, "measurements") == [
        {"propertyId": "900001", "pod": "IT001E00000000", "startOn": "2025-10-25", "first": 100}]


async def test_electricity_history_resumes_after_the_last_written_hour(octo):
    provider, kraken, supplies = octo
    after = midnight(date(2026, 10, 24)).astimezone(UTC)
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], after)
    assert summary(readings) == [(date(2026, 10, 25), 5.875), (date(2026, 10, 27), 5.5)]
    assert calls(kraken, "measurements")[0]["startOn"] == "2026-10-23"


async def test_electricity_reading_off_the_hour_starts_at_its_hour(octo):
    provider, kraken, supplies = octo
    data = load("measurements_ee_history.json")
    ee_edges(data)[0]["node"]["readAt"] = "2026-10-20T00:17:42+02:00"
    kraken.measurements = [data]
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert readings[0].start == datetime(2026, 10, 19, 22, tzinfo=UTC)


@pytest.mark.parametrize("dirty", [None, "NaN", "-inf", "-1", "x"])
async def test_electricity_dirty_value_drops_both_days_around_it(octo, dirty):
    provider, kraken, supplies = octo
    data = load("measurements_ee_history.json")
    ee_edges(data)[2]["node"]["value"] = dirty  # Oct 22
    kraken.measurements = [data]
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    starts = [d for d, _ in summary(readings)]
    assert date(2026, 10, 21) not in starts and date(2026, 10, 22) not in starts
    assert date(2026, 10, 20) in starts and date(2026, 10, 23) in starts


async def test_electricity_naive_or_missing_time_is_ignored(octo):
    provider, kraken, supplies = octo
    data = load("measurements_ee_history.json")
    ee_edges(data).append({"node": {"value": "9999", "unit": "kwh", "readAt": "2026-10-29T00:00:00"}})
    ee_edges(data).append({"node": {"value": "9999", "unit": "kwh", "readAt": None}})
    kraken.measurements = [data]
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    assert len(readings) == 7


@pytest.mark.parametrize("second,expected", [
    ("2026-10-22T00:20:00+02:00", [(date(2026, 10, 21), 5.5), (date(2026, 10, 22), 7.25)]),
    (None, []),
], ids=["same value", "different value"])
async def test_electricity_measurements_in_the_same_hour_are_grouped(octo, second, expected):
    provider, kraken, supplies = octo
    data = load("measurements_ee_history.json")
    edges = ee_edges(data)
    duplicate = {"node": {**edges[2]["node"], "readAt": "2026-10-22T00:20:00+02:00"}}
    if second is None:
        duplicate["node"]["value"] = "4312"
    edges.insert(2, duplicate)
    kraken.measurements = [data]
    readings = await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None)
    around = [(d, v) for d, v in summary(readings) if date(2026, 10, 21) <= d <= date(2026, 10, 22)]
    assert around == expected


def daily_series(first: date, count: int) -> list[dict]:
    """Cumulative daily measurements at local midnight, increments 1.0, 1.25, 1.5..."""
    total, nodes = 1000.0, []
    for i in range(count):
        nodes.append({"node": {"value": f"{total:.3f}", "unit": "kwh",
                               "readAt": midnight(first + timedelta(days=i)).isoformat()}})
        total += 1 + (i % 4) * 0.25
    return nodes


async def test_electricity_history_pages_forward_until_one_shot_total(octo, monkeypatch):
    provider, kraken, supplies = octo
    series = daily_series(date(2025, 11, 1), 150)
    original = kraken._next

    def page(queue, default):
        if queue is not kraken.measurements:
            return original(queue, default)
        v = kraken.calls[-1][1]
        start = date.fromisoformat(v["startOn"])
        nodes = [n for n in series if date.fromisoformat(n["node"]["readAt"][:10]) >= start][: v["first"]]
        return {"data": {"property": {"measurements": {"edges": nodes}}}}

    monkeypatch.setattr(kraken, "_next", page)
    electricity = supplies[Utility.ELECTRICITY]
    imported: list[Reading] = []
    after = None
    for _ in range(5):
        batch = [r for r in await provider.async_fetch_history(electricity, after)
                 if after is None or r.start > after]
        if not batch:
            break
        imported += batch
        after = max(r.start for r in batch).astimezone(UTC)

    assert len(calls(kraken, "measurements")) == 3  # 99 intervals, 50, then nothing new
    assert all(v["first"] == 100 for v in calls(kraken, "measurements"))
    expected = [(midnight(date(2025, 11, 1) + timedelta(days=i)), 1 + (i % 4) * 0.25) for i in range(149)]
    assert [(r.start, r.value) for r in imported] == expected
    assert sum(r.value for r in imported) == pytest.approx(
        float(series[-1]["node"]["value"]) - float(series[0]["node"]["value"]))


@pytest.mark.parametrize("fixture", ["measurements_ee_none.json", "measurements_ee_one.json"])
async def test_closed_electricity_supply_with_no_measurements_gives_nothing(octo, fixture):
    provider, kraken, supplies = octo
    kraken.measurements = [load(fixture)]
    assert await provider.async_fetch_history(supplies[Utility.ELECTRICITY], None) == []


# --- errors ------------------------------------------------------------------------


@pytest.mark.parametrize("utility,kind", [(Utility.GAS, "gas_readings"), (Utility.ELECTRICITY, "measurements")])
async def test_network_error_fails_the_history(octo, utility, kind):
    provider, kraken, supplies = octo
    setattr(kraken, kind, [ClientConnectionError()])
    with pytest.raises(ProviderError):
        await provider.async_fetch_history(supplies[utility], None)


@pytest.mark.parametrize("utility,kind", [(Utility.GAS, "gas_readings"), (Utility.ELECTRICITY, "measurements")])
async def test_graphql_error_fails_the_history(octo, utility, kind):
    provider, kraken, supplies = octo
    setattr(kraken, kind, [kraken_error("KT-CT-7899")])
    with pytest.raises(ProviderError):
        await provider.async_fetch_history(supplies[utility], None)


async def test_rejected_refresh_token_asks_for_reauth(hass, aioclient_mock, freezer):
    freezer.move_to(NOW)
    kraken = install(aioclient_mock)
    provider = make_provider(hass, {"email": "test@example.com", "refresh_token": "rt-old"})
    supplies = {s.utility: s for s in await provider.async_list_supplies()}
    provider._token = None  # the access token expired: renew with the refresh token
    kraken.refresh = [kraken_error("KT-CT-1135")]
    with pytest.raises(ProviderAuthError):
        await provider.async_fetch_history(supplies[Utility.GAS], None)
