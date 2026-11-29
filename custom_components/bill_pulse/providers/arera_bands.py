"""ARERA time bands (F1, F2, F3) of Italian electricity tariffs.

Source: ARERA deliberation 181/06, Tabella 1:

- F1: Monday to Friday, 08:00-19:00;
- F2: Monday to Friday, 07:00-08:00 and 19:00-23:00; Saturday, 07:00-23:00;
- F3: Monday to Saturday, 23:00-07:00; Sundays and holidays, all day.

Holidays in the table: 1 January, 6 January, Easter Monday, 25 April, 1 May,
2 June, 15 August, 1 November, 8 December, 25 December, 26 December. 4 October
is not in the table and is treated as a working day.

Pure module: standard library only, no Home Assistant imports. Callers must
pass timezone-aware datetimes; the band is decided on Europe/Rome local time.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

ROME = ZoneInfo("Europe/Rome")
BANDS = ("F1", "F2", "F3")

_FIXED_HOLIDAYS = frozenset(
    {(1, 1), (1, 6), (4, 25), (5, 1), (6, 2), (8, 15), (11, 1), (12, 8), (12, 25), (12, 26)}
)


def _easter_sunday(year: int) -> date:
    """Gregorian Easter Sunday (Meeus/Jones/Butcher algorithm)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    weekday_offset = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * weekday_offset) // 451
    month, day = divmod(h + weekday_offset - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _is_holiday(day: date) -> bool:
    if (day.month, day.day) in _FIXED_HOLIDAYS:
        return True
    return day == _easter_sunday(day.year) + timedelta(days=1)


def band_of(moment: datetime) -> str:
    """Band ("F1", "F2" or "F3") of the hour starting at ``moment``.

    ``moment`` must be timezone-aware; it is converted to Europe/Rome.
    """
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("band_of needs a timezone-aware datetime")
    local = moment.astimezone(ROME)
    weekday = local.weekday()
    if weekday == 6 or _is_holiday(local.date()) or local.hour < 7 or local.hour >= 23:
        return "F3"
    if weekday == 5:
        return "F2"
    return "F1" if 8 <= local.hour < 19 else "F2"


def split_by_band(hours: list[tuple[datetime, float]]) -> dict[str, float]:
    """Sum the values of ``(hour start, value)`` pairs per band; all three keys are always present."""
    totals = dict.fromkeys(BANDS, 0.0)
    for start, value in hours:
        totals[band_of(start)] += value
    return totals
