"""Pure statistics core: ids, metadata and hourly cumulative rows."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import valid_statistic_id

from custom_components.bill_pulse.models import Granularity, Reading
from custom_components.bill_pulse.statistics import (
    build_rows,
    consumption_metadata,
    cost_metadata,
    cost_rows,
    statistic_id,
)

ROME = ZoneInfo("Europe/Rome")
H = Granularity.HOUR


def r(start, value, granularity=H):
    return Reading(start=start, value=value, granularity=granularity)


def utc(*args):
    return datetime(*args, tzinfo=UTC)


# --- ids -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "kind", "expected"),
    [
        ("electricity-AB12", "consumption", "bill_pulse:electricity_ab12_consumption"),
        ("gas-123:4", "cost", "bill_pulse:gas_123_4_cost"),
        ("gas--X..y_", "consumption", "bill_pulse:gas_x_y_consumption"),
        ("Électricité-9", "cost", "bill_pulse:lectricit_9_cost"),
    ],
)
def test_statistic_id_is_normalised_and_valid(key, kind, expected):
    sid = statistic_id(key, kind)
    assert sid == expected
    assert valid_statistic_id(sid)


def test_statistic_id_is_stable():
    assert statistic_id("electricity-AB12", "consumption") == statistic_id(
        "electricity-AB12", "consumption"
    )


# --- metadata --------------------------------------------------------------


@pytest.mark.parametrize(("unit", "unit_class"), [("kWh", "energy"), ("m³", "volume")])
def test_consumption_metadata(unit, unit_class):
    sid = statistic_id("gas-1", "consumption")
    meta = consumption_metadata(sid, "Octopus Gas – consumi", unit)
    assert meta == {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Octopus Gas – consumi",
        "source": "bill_pulse",
        "statistic_id": sid,
        "unit_class": unit_class,
        "unit_of_measurement": unit,
    }


def test_consumption_metadata_units_are_accepted_by_ha():
    from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

    assert consumption_metadata("bill_pulse:a_consumption", "x", "kWh")["unit_of_measurement"] in EnergyConverter.VALID_UNITS
    assert consumption_metadata("bill_pulse:a_consumption", "x", "m³")["unit_of_measurement"] in VolumeConverter.VALID_UNITS


def test_cost_metadata():
    sid = statistic_id("gas-1", "cost")
    assert cost_metadata(sid, "Octopus Gas – costo energia (stima)") == {
        "has_sum": True,
        "mean_type": StatisticMeanType.NONE,
        "name": "Octopus Gas – costo energia (stima)",
        "source": "bill_pulse",
        "statistic_id": sid,
        "unit_class": None,
        "unit_of_measurement": "EUR",
    }


# --- rows: alignment -------------------------------------------------------


def test_rows_start_at_the_utc_hour_and_sum_from_start_sum():
    rows = build_rows(
        [
            r(datetime(2026, 11, 2, 10, 0, tzinfo=ROME), 0.5),
            r(datetime(2026, 11, 2, 11, 45, tzinfo=ROME), 1.25),
        ],
        None,
        100.0,
    )
    assert rows == [
        {"start": utc(2026, 11, 2, 9), "state": 0.5, "sum": 100.5},
        {"start": utc(2026, 11, 2, 10), "state": 1.25, "sum": 101.75},
    ]
    for row in rows:
        assert row["start"].tzinfo is UTC
        assert (row["start"].minute, row["start"].second, row["start"].microsecond) == (0, 0, 0)


def test_rows_are_sorted_and_same_hour_is_summed():
    day = datetime(2026, 11, 2, tzinfo=ROME)
    rows = build_rows(
        [
            r(day + timedelta(hours=3), 2.0),
            r(day + timedelta(hours=1, minutes=15), 1.0),
            r(day + timedelta(hours=1, minutes=45), 0.5),
        ],
        None,
        0.0,
    )
    assert [(x["start"], x["state"], x["sum"]) for x in rows] == [
        (utc(2026, 11, 2, 0), 1.5, 1.5),
        (utc(2026, 11, 2, 2), 2.0, 3.5),
    ]


def test_month_at_local_midnight():
    # Summer (UTC+2) and winter (UTC+1) months.
    rows = build_rows(
        [
            r(datetime(2026, 7, 1, tzinfo=ROME), 30.0, Granularity.MONTH),
            r(datetime(2026, 1, 1, tzinfo=ROME), 120.0, Granularity.MONTH),
        ],
        None,
        0.0,
    )
    assert [(x["start"], x["sum"]) for x in rows] == [
        (utc(2025, 12, 31, 23), 120.0),
        (utc(2026, 6, 30, 22), 150.0),
    ]
    assert [x["start"].astimezone(ROME).hour for x in rows] == [0, 0]


def _local_day_hours(day):
    """One reading per real hour of a local day (23, 24 or 25)."""
    start = datetime(day.year, day.month, day.day, tzinfo=ROME).astimezone(UTC)
    end = (datetime(day.year, day.month, day.day, tzinfo=ROME) + timedelta(days=1)).astimezone(UTC)
    out, t = [], start
    while t < end:
        out.append(r(t.astimezone(ROME), 1.0))
        t += timedelta(hours=1)
    return out


def test_dst_end_day_has_25_rows():
    readings = _local_day_hours(datetime(2026, 10, 25))
    assert len(readings) == 25
    rows = build_rows(readings, None, 0.0)
    assert len(rows) == 25
    assert rows[0]["start"] == utc(2026, 10, 24, 22)
    assert rows[-1]["start"] == utc(2026, 10, 25, 22)
    assert rows[-1]["sum"] == 25.0
    assert len({x["start"] for x in rows}) == 25


def test_dst_end_repeated_local_hour_stays_two_rows():
    # 02:00 local happens twice on 2026-10-25 (fold=0 is UTC+2, fold=1 is UTC+1).
    first = datetime(2026, 10, 25, 2, 30, tzinfo=ROME, fold=0)
    second = datetime(2026, 10, 25, 2, 30, tzinfo=ROME, fold=1)
    rows = build_rows([r(first, 1.0), r(second, 2.0)], None, 0.0)
    assert [(x["start"], x["state"]) for x in rows] == [
        (utc(2026, 10, 25, 0), 1.0),
        (utc(2026, 10, 25, 1), 2.0),
    ]


def test_dst_start_day_has_23_rows():
    readings = _local_day_hours(datetime(2026, 3, 29))
    assert len(readings) == 23
    rows = build_rows(readings, None, 0.0)
    assert len(rows) == 23
    assert rows[0]["start"] == utc(2026, 3, 28, 23)
    assert rows[-1]["start"] == utc(2026, 3, 29, 21)
    assert rows[-1]["sum"] == 23.0


# --- rows: continuity and dirty values -------------------------------------


def test_readings_at_or_before_after_are_dropped():
    after = utc(2026, 11, 2, 10)
    rows = build_rows(
        [
            r(utc(2026, 11, 2, 9), 5.0),
            r(utc(2026, 11, 2, 10), 5.0),
            r(utc(2026, 11, 2, 10, 30), 5.0),  # same hour as the last written row
            r(utc(2026, 11, 2, 11), 1.0),
        ],
        after,
        50.0,
    )
    assert rows == [{"start": utc(2026, 11, 2, 11), "state": 1.0, "sum": 51.0}]


def test_reimport_of_written_rows_adds_nothing():
    readings = [r(utc(2026, 11, 2, h), 1.0) for h in range(5)]
    first = build_rows(readings, None, 0.0)
    again = build_rows(readings, first[-1]["start"], first[-1]["sum"])
    assert again == []


@pytest.mark.parametrize(
    "bad", [-0.1, float("nan"), float("inf"), float("-inf"), None, "1.5", True]
)
def test_dirty_values_are_dropped(bad):
    rows = build_rows(
        [r(utc(2026, 11, 2, 1), bad), r(utc(2026, 11, 2, 2), 2.0)], None, 10.0
    )
    assert rows == [{"start": utc(2026, 11, 2, 2), "state": 2.0, "sum": 12.0}]


def test_zero_is_a_real_value():
    rows = build_rows([r(utc(2026, 11, 2, 1), 0)], None, 3.0)
    assert rows == [{"start": utc(2026, 11, 2, 1), "state": 0.0, "sum": 3.0}]


def test_naive_start_is_dropped():
    rows = build_rows([r(datetime(2026, 11, 2, 1), 1.0)], None, 0.0)
    assert rows == []


def test_sum_never_decreases():
    readings = [r(utc(2026, 11, 2, h % 24), v) for h, v in enumerate([1, -5, 2, float("nan"), 0, 3])]
    rows = build_rows(readings, None, 7.0)
    sums = [x["sum"] for x in rows]
    assert sums == sorted(sums) and sums[0] >= 7.0


def test_empty_input():
    assert build_rows([], None, 0.0) == []


# --- cost rows -------------------------------------------------------------


def test_cost_rows():
    rows = build_rows(
        [r(utc(2026, 11, 2, 1), 2.0), r(utc(2026, 11, 2, 2), 0.5)], None, 999.0
    )
    cost = cost_rows(rows, 0.25, 10.0)
    assert [x["start"] for x in cost] == [x["start"] for x in rows]
    assert [x["state"] for x in cost] == pytest.approx([0.5, 0.125])
    assert [x["sum"] for x in cost] == pytest.approx([10.5, 10.625])


def test_cost_rows_do_not_mutate_input():
    rows = build_rows([r(utc(2026, 11, 2, 1), 2.0)], None, 0.0)
    snapshot = [dict(x) for x in rows]
    cost_rows(rows, 0.3, 0.0)
    assert rows == snapshot


def test_cost_rows_empty():
    assert cost_rows([], 0.3, 4.0) == []


# --- hardening -------------------------------------------------------------


@pytest.mark.parametrize("key", ["", "-", ":::", "--__--"])
def test_statistic_id_rejects_keys_with_nothing_left(key):
    with pytest.raises(ValueError):
        statistic_id(key, "consumption")


def test_huge_int_value_is_dropped():
    rows = build_rows(
        [r(utc(2026, 11, 2, 1), 10**400), r(utc(2026, 11, 2, 2), 1.0)], None, 0.0
    )
    assert rows == [{"start": utc(2026, 11, 2, 2), "state": 1.0, "sum": 1.0}]


def test_reading_that_would_overflow_the_hour_is_dropped():
    rows = build_rows(
        [r(utc(2026, 11, 2, 1, 0), 1e308), r(utc(2026, 11, 2, 1, 30), 1e308)],
        None,
        0.0,
    )
    assert rows == [{"start": utc(2026, 11, 2, 1), "state": 1e308, "sum": 1e308}]


def test_row_that_would_overflow_the_sum_is_dropped():
    rows = build_rows(
        [r(utc(2026, 11, 2, 1), 1e308), r(utc(2026, 11, 2, 2), 1e308)], None, 0.0
    )
    assert rows == [{"start": utc(2026, 11, 2, 1), "state": 1e308, "sum": 1e308}]


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1.0])
def test_invalid_start_sum_gives_no_rows(bad):
    assert build_rows([r(utc(2026, 11, 2, 1), 1.0)], None, bad) == []


@pytest.mark.parametrize(
    "bad", [-1.0, float("nan"), float("inf"), float("-inf"), None, "0.3", True, 10**400]
)
def test_cost_rows_invalid_price_gives_nothing(bad):
    rows = build_rows([r(utc(2026, 11, 2, 1), 2.0)], None, 0.0)
    assert cost_rows(rows, bad, 0.0) == []


@pytest.mark.parametrize("bad", [-1.0, float("nan"), float("inf"), None, "0", True])
def test_cost_rows_invalid_start_sum_gives_nothing(bad):
    rows = build_rows([r(utc(2026, 11, 2, 1), 2.0)], None, 0.0)
    assert cost_rows(rows, 0.3, bad) == []


def test_cost_rows_zero_price_is_valid():
    rows = build_rows([r(utc(2026, 11, 2, 1), 2.0)], None, 0.0)
    assert cost_rows(rows, 0, 5.0) == [{"start": utc(2026, 11, 2, 1), "state": 0.0, "sum": 5.0}]
