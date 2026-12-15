"""Eni Plenitude provider (customer area of eniplenitude.com).

Only the Gigya session is stored (email and login_token, about 30 days): the
password is used once, for the first login, and then dropped. When the Gigya
session ends the provider raises ProviderAuthError and Home Assistant asks for
the password again. Transport and sessions live in plenitude_api.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import aiohttp
from homeassistant.util import dt as dt_util

from ..models import (
    Bill,
    BillStatus,
    Consumption,
    Contract,
    Granularity,
    MonthToDate,
    NextBill,
    Reading,
    Supply,
    SupplyStatus,
    Utility,
)
from .arera_bands import BANDS, ROME, split_by_band
from .base import AuthField, Provider, ProviderAuthError, ProviderError
from .nen import parse_number
from .plenitude_api import PlenitudeClient

_LOGGER = logging.getLogger(__name__)

_UTILITY = {"POWER": Utility.ELECTRICITY, "GAS": Utility.GAS}
_LABEL = {Utility.ELECTRICITY: "Electricity", Utility.GAS: "Gas"}
_CONTRACT_UNIT = {Utility.ELECTRICITY: "kWh", Utility.GAS: "Smc"}
# clientType of the energy profile entry of each utility.
_PROFILE_TYPE = {Utility.ELECTRICITY: "LIGHT", Utility.GAS: "GAS"}
_PRICE_TYPE = {"FISSA": "fixed", "VARIABILE": "variable", "INDICIZZATA": "variable"}

# "type" of analysis/consumptions: one day (hourly values), one month (daily
# values per activity), one year (gas: monthly values in additionalData).
_VIEW_DAY, _VIEW_MONTH, _VIEW_YEAR = "0", "2", "3"
_TOTAL_ACTIVITY = 0  # measured total; 1-8 are the portal's estimated categories
_MONTHS_TRIED = 2  # the last calendar month, then the one before
_DAY_REQUESTS = 3  # at a time, as the web app was measured to tolerate
# A month without bands is read again until this long after its end; then a
# day that never adds up (values that cannot be placed) is final.
_SETTLE = timedelta(days=7)
_MISMATCH = 0.01  # bands vs month total, beyond which a debug line is written
# Payment method of a bill paid by direct debit (seen on 2026-12-15): the
# portal marks it PAGATA as soon as it is issued, the debit comes on the due date.
_DIRECT_DEBIT = "DOMICILIAZIONE_BANCARIA"
# History for the statistics: only final days (at least this old), at most
# this far back, and at most this many day views per call.
_FINAL_AFTER = timedelta(days=3)
_HISTORY_MONTHS = 13
_HISTORY_DAYS = 31
# An empty batch is passed over only if it ends this long before the last
# final day (data this late is not coming) and came back empty twice.
_HISTORY_LATE = timedelta(days=31)


def _utc_iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time.min, ROME)


def _day_period(day: date) -> dict[str, str]:
    """As the web app: the next local midnight in UTC, and the day itself at 00:00Z."""
    return {"startTime": _utc_iso(_midnight(day + timedelta(days=1))), "endTime": f"{day.isoformat()}T00:00:00.000Z"}


def _last_day(year: int, month: int) -> date:
    return date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)


def _month_period(year: int, month: int) -> dict[str, str]:
    """As the web app: local midnight of day 2 in UTC, and the last day at 23:00Z."""
    return {
        "startTime": _utc_iso(_midnight(date(year, month, 2))),
        "endTime": f"{_last_day(year, month).isoformat()}T23:00:00.000Z",
    }


def _year_period(year: int) -> dict[str, str]:
    return {"startTime": f"{year}-01-01T00:00:00.000Z", "endTime": f"{year}-12-31T23:00:00.000Z"}


def _previous_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _number(value: Any) -> float | None:
    number = parse_number(value)
    return number if number is not None and math.isfinite(number) else None


def _month_state(c: Consumption) -> dict[str, Any]:
    return {"value": c.value, "unit": c.unit, "period": c.period, "granularity": str(c.granularity),
            "tou": c.tou, "tou_share": c.tou_share, "estimated": c.estimated}


def _bands_or_none(value: Any) -> dict[str, float] | None | bool:
    """A {F1, F2, F3} dict of numbers, None, or False when unreadable."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != set(BANDS):
        return False
    numbers = {band: _number(value[band]) for band in BANDS}
    return False if None in numbers.values() else numbers


def _month_from_state(item: Any) -> Consumption | None:
    """A cached closed month, or None when the stored item cannot be read."""
    if not isinstance(item, dict):
        return None
    value, unit, period = _number(item.get("value")), item.get("unit"), item.get("period")
    tou, share = _bands_or_none(item.get("tou")), _bands_or_none(item.get("tou_share"))
    if (value is None or not isinstance(unit, str) or not isinstance(period, str)
            or item.get("granularity") != str(Granularity.MONTH) or tou is False or share is False):
        return None
    return Consumption(value, unit, period, Granularity.MONTH, tou=tou, estimated=item.get("estimated") is True,
                       tou_share=share)


def _rows(data: Any) -> list[dict]:
    items = data.get("consumptionList") if isinstance(data, dict) else None
    return [item for item in items or [] if isinstance(item, dict)] if isinstance(items, list) else []


def _values(row: dict | None) -> list:
    values = (row or {}).get("data")
    return values if isinstance(values, list) else []


def _month_total_list(data: Any) -> list:
    """Values of the measured total of a month view: only the row with activityId 0."""
    return _values(next((r for r in _rows(data) if r.get("activityId") == _TOTAL_ACTIVITY), None))


def _day_total_list(data: Any) -> list:
    """Values of a day view: the row with activityId 0, else the first without one, else the first.

    Whether day views carry activityId is not known (the reference reads the first row).
    """
    rows = _rows(data)
    row = (
        next((r for r in rows if r.get("activityId") == _TOTAL_ACTIVITY), None)
        or next((r for r in rows if "activityId" not in r), None)
        or next(iter(rows), None)
    )
    return _values(row)


def _month_days(data: Any, year: int, month: int) -> dict[date, float]:
    """Daily totals of a month view; days are named dd/mm."""
    days: dict[date, float] = {}
    for entry in _month_total_list(data):
        if not isinstance(entry, dict) or (value := _number(entry.get("consumption"))) is None:
            continue
        try:
            day_text, month_text = str(entry.get("name")).split("/")
            if int(month_text) == month:
                days[date(year, month, int(day_text))] = value
        except ValueError:
            continue
    return days


def _day_entries(data: Any, day: date) -> list[tuple[datetime, Any]] | None:
    """Entries of a day view with the UTC hour each one belongs to, or None if they cannot be placed.

    The server's hour names are wrong on clock-change days. When the count
    matches the day's length (23, 24 or 25 hours) each value is placed by its
    position from local midnight, one hour at a time in UTC. Otherwise (25
    October 2026 came with 21 values, adding up to the day's total) each value
    goes to the hour of its startTime (epoch seconds), which must be on the hour,
    inside the day and increasing; the hours without a value stay empty.
    """
    start = _midnight(day).astimezone(UTC)
    end = _midnight(day + timedelta(days=1)).astimezone(UTC)
    entries = _day_total_list(data)
    if len(entries) == (end - start) // timedelta(hours=1):
        return [(start + timedelta(hours=index), entry) for index, entry in enumerate(entries)]
    placed: list[tuple[datetime, Any]] = []
    for entry in entries:
        moment = entry.get("startTime") if isinstance(entry, dict) else None
        if isinstance(moment, bool) or not isinstance(moment, (int, float)) or moment % 3600:
            return None
        hour = datetime.fromtimestamp(moment, UTC)
        if not start <= hour < end or (placed and hour <= placed[-1][0]):
            return None
        placed.append((hour, entry))
    return placed or None


def _day_hours(data: Any, day: date) -> list[tuple[datetime, float]] | None:
    """Hours of a day view (placed as _day_entries), or None if the day does not add up."""
    entries = _day_entries(data, day)
    if entries is None:
        return None
    hours = []
    for hour, entry in entries:
        value = _number(entry.get("consumption")) if isinstance(entry, dict) else None
        if value is None:
            return None
        hours.append((hour, value))
    return hours


def _day_readings(data: Any, day: date) -> list[Reading]:
    """Hourly readings of a day view for the statistics.

    Values are placed as _day_entries: a day that cannot be placed gives
    nothing. An invalid value (null, negative, not finite) drops that hour only.
    """
    readings = []
    for hour, entry in _day_entries(data, day) or []:
        value = _number(entry.get("consumption")) if isinstance(entry, dict) else None
        if value is not None and value >= 0:
            readings.append(Reading(hour, value, Granularity.HOUR))
    return readings


def _months_before(day: date, months: int) -> date:
    """The same day `months` earlier (the last day of that month if shorter)."""
    year, month = divmod(day.year * 12 + day.month - 1 - months, 12)
    month += 1
    return date(year, month, min(day.day, _last_day(year, month).day))


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _parse_date(value: Any) -> date | None:
    """A dd/mm/yyyy date of the customer area."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def _bill_status(item: dict, due: date | None, today: date) -> BillStatus:
    """statoPagamento PAGATA is paid (the only value seen, 2026-12-15), or
    scheduled while a direct debit's due date is still ahead; otherwise an
    amount still to pay is unpaid, or overdue after the due date."""
    state = item.get("statoPagamento")
    if state == "PAGATA":
        if item.get("metodoPagamento") == _DIRECT_DEBIT and due is not None and due > today:
            return BillStatus.SCHEDULED
        return BillStatus.PAID
    to_pay = _number(item.get("importoPagare"))
    if to_pay is not None and to_pay > 0:
        return BillStatus.OVERDUE if due is not None and due < today else BillStatus.UNPAID
    _LOGGER.debug("Plenitude: bill payment state %s not mapped", state if isinstance(state, str) else None)
    return BillStatus.UNKNOWN


def _bill(data: Any, today: date) -> Bill:
    """The latest bill of the account's bill list, and the expected date of the next one.

    The list holds the account's bills (bollette) with dates as dd/mm/yyyy;
    importo is the bill's total (checked against the PDF on 2026-12-15).
    """
    data = data if isinstance(data, dict) else {}
    upcoming = data.get("prossimaBolletta")
    expected = _parse_date(upcoming.get("emissionePrevista")) if isinstance(upcoming, dict) else None
    next_bill = NextBill(None, expected) if expected else None
    items = data.get("bollette")
    bills = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
    if not bills:
        return Bill(None, "EUR", None, None, BillStatus.UNKNOWN, next=next_bill)
    latest = max(bills, key=lambda item: _parse_date(item.get("emissione")) or date.min)
    due = _parse_date(latest.get("scadenza"))
    return Bill(_number(latest.get("importo")), "EUR", _parse_date(latest.get("emissione")), due,
                _bill_status(latest, due, today), next=next_bill)


class PlenitudeProvider(Provider):
    KEY = "plenitude"
    NAME = "Eni Plenitude"
    AUTH_FIELDS = (AuthField("email", False), AuthField("password", True))
    POLL_INTERVAL = timedelta(hours=6)
    OWN_SESSION = True

    def __init__(self, session: aiohttp.ClientSession, credentials: dict[str, str]) -> None:
        super().__init__(session, dict(credentials))
        self._email = credentials.get("email", "").strip()
        self._client = PlenitudeClient(
            session, credentials.get("login_token") or None, credentials.get("gigya_cookies")
        )
        self._login_lock = asyncio.Lock()
        self._profile_warned = False
        # Complete months do not change: (supply key, "YYYY-MM") -> Consumption.
        self._months: dict[tuple[str, str], Consumption] = {}
        self._day_slots = asyncio.Semaphore(_DAY_REQUESTS)
        # History, in memory only: first day to ask after an old batch that
        # had no data at all (e.g. before the supply started), so the backfill
        # moves on; and the first day of the last empty batch, to pass a batch
        # over only when it comes back empty twice.
        self._history_from: dict[str, date] = {}
        self._history_empty: dict[str, date] = {}

    def cache_state(self) -> dict[str, Any] | None:
        """The closed months (total and bands), so a restart does not read them again."""
        if not self._months:
            return None
        return {"months": {f"{key}|{month}": _month_state(c) for (key, month), c in self._months.items()}}

    def restore_cache(self, state: dict[str, Any]) -> None:
        months = state.get("months") if isinstance(state, dict) else None
        if not isinstance(months, dict):
            return
        for name, item in months.items():
            key, sep, month = str(name).rpartition("|")
            consumption = _month_from_state(item)
            if sep and key and consumption is not None and consumption.period == month:
                self._months[(key, month)] = consumption

    def stored_credentials(self) -> dict[str, Any]:
        stored: dict[str, Any] = {"email": self._email}
        if self._client.login_token:
            stored["login_token"] = self._client.login_token
        if self._client.device_cookies:
            stored["gigya_cookies"] = [dict(cookie) for cookie in self._client.device_cookies]
        return stored

    async def _request(self, method: str, path: str, body: dict | None = None) -> Any:
        async with self._login_lock:
            if password := self._credentials.get("password"):
                old = self._client.login_token
                await self._client.async_login(self._email, password)
                # Drops the password: from now on only the Gigya session is used.
                self._credentials = self.stored_credentials()
                if self._client.login_token != old and self.on_credentials_update is not None:
                    self.on_credentials_update(self.stored_credentials())
        return await self._client.async_request(method, path, body)

    async def _account(self) -> tuple[str, str]:
        data = await self._request("GET", "/api/c360/init")
        if not isinstance(data, dict):
            raise ProviderError("no customer data")
        client, account = _text(data.get("codiceCliente")), _text(data.get("codiceContoDefault"))
        if not client or not account:
            raise ProviderError("no customer data")
        return client, account

    async def _profiles(self, client: str, account: str, items: list[dict]) -> list[dict]:
        """Energy profile entries (contractId, houseId), asked as the web app does.

        Only when a supply has the consumption analysis (flagMidori); one request
        per electricity supply with the PDR of the first gas supply, or one with
        an empty POD for an account with gas only. A failed request leaves the
        supplies without ids (consumption unavailable) but listed.
        """
        if all(item.get("flagMidori") is False for item in items):
            return []
        pdr = next((p for item in items if item.get("tipo") == "GAS" and (p := _text(item.get("pdr")))), "")
        pods = [p for item in items if item.get("tipo") == "POWER" and (p := _text(item.get("pod")))]
        bodies = [{"pod": pod, "pdr": pdr} for pod in pods] or ([{"pod": "", "pdr": pdr}] if pdr else [])
        entries: list[dict] = []
        for body in bodies:
            try:
                data = await self._request(
                    "POST", f"/api/profilo-energetico-services/{account}/users/{client}/supplies", body
                )
            except ProviderAuthError:
                raise
            except ProviderError:
                # Warned once: an account the profile refuses refuses it at every update.
                level = logging.DEBUG if self._profile_warned else logging.WARNING
                _LOGGER.log(level, "Plenitude: energy profile unavailable, consumption will be missing")
                self._profile_warned = True
                continue
            found = (data or {}).get("fornitureClienteMidori4FE") if isinstance(data, dict) else None
            entries.extend(e for e in found or [] if isinstance(e, dict))
        return entries

    # --- interface -------------------------------------------------------------

    async def async_validate(self) -> str:
        return (await self._account())[0].lower()

    async def async_list_supplies(self) -> list[Supply]:
        client, account = await self._account()
        data = await self._request("GET", f"/api/contiServices/conti/{account}/lista-forniture")
        items = data.get("fornitura") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ProviderError("no supply list")
        items = [item for item in items if isinstance(item, dict)]
        profiles = await self._profiles(client, account, items)

        supplies: list[Supply] = []
        counts: dict[Utility, int] = {}
        matched: set[int] = set()
        for item in items:
            utility = _UTILITY.get(item.get("tipo"))
            # assetId: listed for every supply, unlike contractId (only with
            # the consumption analysis, and refused for some dual accounts).
            asset_id = _text(item.get("assetId"))
            if utility is None or asset_id is None:
                _LOGGER.debug("Plenitude: supply of type %s without a usable id skipped", item.get("tipo"))
                continue
            pod, pdr = _text(item.get("pod")), _text(item.get("pdr"))
            # Each profile entry carries both codes of the house: clientType
            # tells the utility apart.
            code_field, code = ("lightCode", pod) if utility is Utility.ELECTRICITY else ("gasCode", pdr)
            index = next(
                (
                    i for i, p in enumerate(profiles)
                    if i not in matched and code
                    and str(p.get("clientType") or "").upper() == _PROFILE_TYPE[utility]
                    and _text(p.get(code_field)) == code
                ),
                None,
            )
            profile = profiles[index] if index is not None else None
            if index is not None:
                matched.add(index)
            status = item.get("status")
            if status != "ATTIVO":
                _LOGGER.debug("Plenitude: supply status %s treated as closed", status)
            counts[utility] = counts.get(utility, 0) + 1
            n = counts[utility]
            supplies.append(
                Supply(
                    key=f"{utility}-{asset_id}",
                    utility=utility,
                    status=SupplyStatus.ACTIVE if status == "ATTIVO" else SupplyStatus.CLOSED,
                    provider=self.KEY,
                    label=f"Plenitude {_LABEL[utility]}" + (f" {n}" if n > 1 else ""),
                    index=n,
                    private_ref={
                        "client_code": client,
                        "account_code": account,
                        "asset_id": asset_id,
                        "pod": pod,
                        "pdr": pdr,
                        "contract_id": _text((profile or {}).get("contractId")),
                        "house_id": _text((profile or {}).get("houseId")),
                        "offer_name": _text(item.get("prodotto")),
                        "offer_type": _text(item.get("tipologiaOfferta")),
                        "offer_start": _text(item.get("dataInizioValiditaCE")),
                        "offer_end": _text(item.get("dataFineValiditaCE")),
                    },
                )
            )
        return supplies

    async def _consumptions(self, supply: Supply, period: dict[str, str], view: str) -> Any:
        ref = supply.private_ref
        if not ref.get("contract_id") or not ref.get("house_id"):
            raise ProviderError("supply without consumption analysis")
        body = {
            "clientCode": ref.get("client_code"),
            "contractId": ref["contract_id"],
            "houseId": ref["house_id"],
            **period,
            "type": view,
        }
        return await self._request(
            "POST", f"/api/profilo-energetico-services/{ref.get('account_code')}/analysis/consumptions", body
        )

    async def _day(self, supply: Supply, day: date) -> list[tuple[datetime, float]] | None:
        async with self._day_slots:
            data = await self._consumptions(supply, _day_period(day), _VIEW_DAY)
        return _day_hours(data, day)

    async def _electricity_month(self, supply: Supply, year: int, month: int, days: dict[date, float]) -> Consumption:
        period = f"{year:04d}-{month:02d}"
        total = round(sum(days.values()), 3)
        results = await asyncio.gather(*(self._day(supply, day) for day in sorted(days)))
        tou = tou_share = None
        if any(hours is None for hours in results):
            _LOGGER.debug("Plenitude: %s has a day whose hours do not add up, no bands", period)
        else:
            bands = split_by_band([hour for hours in results for hour in hours])
            tou = {band: round(bands[band], 3) for band in BANDS}
            band_total = sum(bands.values())
            if band_total > 0:
                tou_share = {band: round(bands[band] / band_total * 100, 1) for band in BANDS}
            if abs(band_total - total) > _MISMATCH * max(total, band_total):
                _LOGGER.debug("Plenitude: %s bands differ from the month total by more than 1%%", period)
        return Consumption(total, "kWh", period, Granularity.MONTH, tou=tou, tou_share=tou_share)

    async def _month_to_date(self, supply: Supply, today: date) -> MonthToDate | None:
        """Days published so far in the current month; None without any or when the read fails."""
        try:
            data = await self._consumptions(supply, _month_period(today.year, today.month), _VIEW_MONTH)
        except ProviderAuthError:
            raise
        except ProviderError:
            _LOGGER.debug("Plenitude: current month not available")
            return None
        days = _month_days(data, today.year, today.month)
        # The portal lists every day of the month, those not published yet with 0:
        # the month runs up to the last day with consumption.
        published = [day for day, value in days.items() if value > 0]
        if not published:
            return None
        through = max(published)
        value = round(sum(v for day, v in days.items() if day <= through), 3)
        return MonthToDate(value, "kWh", f"{today.year:04d}-{today.month:02d}", through)

    async def _electricity(self, supply: Supply) -> Consumption:
        today = dt_util.now().astimezone(ROME).date()
        closed = await self._closed_month(supply, today)
        return replace(closed, to_date=await self._month_to_date(supply, today))

    async def _closed_month(self, supply: Supply, today: date) -> Consumption:
        """The last complete month (with bands when its days add up)."""
        year, month = _previous_month(today.year, today.month)
        for _ in range(_MONTHS_TRIED):
            key = (supply.key, f"{year:04d}-{month:02d}")
            if key in self._months:
                return self._months[key]
            data = await self._consumptions(supply, _month_period(year, month), _VIEW_MONTH)
            days = _month_days(data, year, month)
            if len(days) == _last_day(year, month).day:
                consumption = await self._electricity_month(supply, year, month, days)
                # Without bands some day may not be final yet: read the month
                # again next poll, until the month has settled.
                if consumption.tou is not None or today > _last_day(year, month) + _SETTLE:
                    self._months[key] = consumption
                return consumption
            _LOGGER.debug("Plenitude: %s incomplete (%d days), trying the month before", key[1], len(days))
            year, month = _previous_month(year, month)
        return Consumption(None, "kWh", None, Granularity.MONTH)

    async def _gas(self, supply: Supply) -> Consumption:
        """Last month with a reading in the year view (not tried on a real account)."""
        year = dt_util.now().astimezone(ROME).year
        for wanted in (year, year - 1):
            data = await self._consumptions(supply, _year_period(wanted), _VIEW_YEAR)
            months: dict[tuple[int, int], float] = {}
            entries = data.get("additionalData") if isinstance(data, dict) else None
            for entry in entries or []:
                if not isinstance(entry, dict):
                    continue
                start, value = entry.get("startTime"), _number(entry.get("consumption"))
                # startTime: epoch seconds of the local start of the month.
                if isinstance(start, bool) or not isinstance(start, (int, float)) or start <= 0:
                    continue
                try:
                    local = datetime.fromtimestamp(start, ROME)
                except (OverflowError, OSError, ValueError):
                    continue
                if local.year == wanted and value is not None and value > 0:
                    months[(local.year, local.month)] = value
            if months:
                (y, m), value = max(months.items())
                return Consumption(round(value, 3), "Smc", f"{y:04d}-{m:02d}", Granularity.MONTH)
        return Consumption(None, "Smc", None, Granularity.MONTH)

    async def async_fetch_consumption(self, supply: Supply) -> Consumption:
        if supply.utility is Utility.GAS:
            return await self._gas(supply)
        return await self._electricity(supply)

    async def _history_day(self, supply: Supply, day: date) -> list[Reading]:
        async with self._day_slots:
            data = await self._consumptions(supply, _day_period(day), _VIEW_DAY)
        return _day_readings(data, day)

    def _history_start(self, supply: Supply, today: date) -> date:
        """The oldest day history may cover: supply start, at most 13 months back."""
        floor = _months_before(today, _HISTORY_MONTHS)
        start = _parse_date(supply.private_ref.get("offer_start"))
        return max(floor, start) if start else floor

    async def _electricity_history(self, supply: Supply, after: datetime | None) -> list[Reading]:
        """Hourly readings of final days, oldest first, at most 31 days per call.

        A day whose hours cannot be placed is skipped, and an invalid hour is
        dropped: since the importer only appends, either stays a gap for good.
        A failed request fails the call (no day is skipped over). The day of
        `after` is asked again until its last hour is written.
        """
        today = dt_util.now().astimezone(ROME).date()
        first = max(self._history_start(supply, today), self._history_from.get(supply.key, date.min))
        if after is not None:
            first = max(first, (after + timedelta(hours=1)).astimezone(ROME).date())
        last = today - _FINAL_AFTER
        days = [first + timedelta(days=i) for i in range(min((last - first).days + 1, _HISTORY_DAYS))]
        if not days:
            return []
        results = await asyncio.gather(*(self._history_day(supply, day) for day in days), return_exceptions=True)
        failures = [r for r in results if isinstance(r, BaseException)]
        if failures:
            raise next((f for f in failures if isinstance(f, ProviderAuthError)), failures[0])
        readings = [reading for day in results for reading in day]
        if readings or days[-1] >= last - _HISTORY_LATE:
            self._history_empty.pop(supply.key, None)
        elif self._history_empty.get(supply.key) == first:
            self._history_from[supply.key] = days[-1] + timedelta(days=1)
            del self._history_empty[supply.key]
        else:
            self._history_empty[supply.key] = first
        return readings

    async def _gas_history(self, supply: Supply, after: datetime | None) -> list[Reading]:
        """Closed months with a reading (> 0) after `after`, at local midnight of the 1st, oldest first."""
        today = dt_util.now().astimezone(ROME).date()
        first = self._history_start(supply, today).replace(day=1)
        if after is not None:
            local = after.astimezone(ROME).date()
            first = max(first, _last_day(local.year, local.month) + timedelta(days=1))
        closed = today.replace(day=1)  # months starting before this one are closed
        readings: list[Reading] = []
        # One year view per year with a month to read: at most two (13 months).
        for year in range(first.year, closed.year + 1):
            if first >= closed or date(year, 1, 1) >= closed:
                break
            data = await self._consumptions(supply, _year_period(year), _VIEW_YEAR)
            entries = data.get("additionalData") if isinstance(data, dict) else None
            months: dict[date, float] = {}
            for entry in entries or []:
                if not isinstance(entry, dict):
                    continue
                start, value = entry.get("startTime"), _number(entry.get("consumption"))
                if isinstance(start, bool) or not isinstance(start, (int, float)) or start <= 0:
                    continue
                try:
                    local = datetime.fromtimestamp(start, ROME).date()
                except (OverflowError, OSError, ValueError):
                    continue
                month = local.replace(day=1)
                if local.year == year and first <= month < closed and value is not None and value > 0:
                    months[month] = value
            readings.extend(Reading(_midnight(m), value, Granularity.MONTH) for m, value in sorted(months.items()))
        return readings

    async def async_fetch_history(self, supply: Supply, after: datetime | None) -> list[Reading]:
        if supply.utility is Utility.GAS:
            return await self._gas_history(supply, after)
        return await self._electricity_history(supply, after)

    async def async_fetch_contract(self, supply: Supply) -> Contract:
        # The offer comes with the supply list, read at every update: no request.
        ref = supply.private_ref
        return Contract(
            offer_name=ref.get("offer_name"),
            unit_price=None,  # the customer area does not show the price
            fixed_fee_monthly=None,
            monthly_installment=None,
            annual_cap=None,
            end_date=_parse_date(ref.get("offer_end")),
            unit=_CONTRACT_UNIT[supply.utility],
            price_type=_PRICE_TYPE.get(ref.get("offer_type")),
        )

    async def async_fetch_bill(self, supply: Supply) -> Bill:
        # The list belongs to the account: every supply of the account gets its latest bill.
        data = await self._request("GET", f"/c360/api/conti/{supply.private_ref.get('account_code')}/bollette")
        return _bill(data, dt_util.now().astimezone(ROME).date())
