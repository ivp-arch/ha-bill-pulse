"""External statistics for the Energy dashboard.

Row building is pure (no hass) so it is tested without the recorder; the
importer writes the rows and keeps the cost price rules.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    get_last_statistics,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfEnergy, UnitOfVolume
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

from .const import CONF_ENERGY_PRICE, DOMAIN
from .models import (
    BlockStatus,
    Contract,
    Reading,
    Supply,
    SupplySnapshot,
    SupplyStatus,
    Utility,
)
from .providers.base import BlockNotSupported, Provider

if TYPE_CHECKING:
    from .coordinator import BillPulseCoordinator

_LOGGER = logging.getLogger(__name__)

_UNIT_CLASS = {
    UnitOfEnergy.KILO_WATT_HOUR: EnergyConverter.UNIT_CLASS,
    UnitOfVolume.CUBIC_METERS: VolumeConverter.UNIT_CLASS,
}
_NOT_ALLOWED = re.compile(r"[^a-z0-9]+")


def statistic_id(supply_key: str, kind: Literal["consumption", "cost"]) -> str:
    """`bill_pulse:<normalised key>_<kind>`, valid for HA's statistic id rules.

    Lower case, every run of characters outside [a-z0-9] becomes one "_",
    no leading or trailing "_". Raises ValueError when nothing is left.
    """
    key = _NOT_ALLOWED.sub("_", supply_key.lower()).strip("_")
    if not key:
        raise ValueError("supply key has no usable characters")
    return f"{DOMAIN}:{key}_{kind}"


def _metadata(sid: str, name: str, unit: str, unit_class: str | None) -> StatisticMetaData:
    return StatisticMetaData(
        has_sum=True,
        mean_type=StatisticMeanType.NONE,
        name=name,
        source=DOMAIN,
        statistic_id=sid,
        unit_class=unit_class,
        unit_of_measurement=unit,
    )


def consumption_metadata(
    statistic_id: str, name: str, unit: Literal["kWh", "m³"]
) -> StatisticMetaData:
    return _metadata(statistic_id, name, unit, _UNIT_CLASS[unit])


def cost_metadata(statistic_id: str, name: str) -> StatisticMetaData:
    return _metadata(statistic_id, name, "EUR", None)


def _valid(value: object) -> bool:
    """A finite number >= 0 (bools and ints too large for a float are not)."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value) and value >= 0
    except OverflowError:
        return False


def _hour(start: datetime) -> datetime | None:
    """Start of the UTC hour containing `start`; None when `start` is naive."""
    if start.tzinfo is None or start.utcoffset() is None:
        return None
    return start.astimezone(UTC).replace(minute=0, second=0, microsecond=0)


def build_rows(
    readings: Iterable[Reading],
    after: datetime | None,
    start_sum: float,
) -> list[StatisticData]:
    """Hourly rows with `state` = the hour's value and `sum` cumulative from `start_sum`.

    Readings are aligned to the start of their UTC hour (Europe/Rome offsets are
    whole hours, so local hour boundaries coincide). Readings in the same hour
    are summed. Dropped, never imported:
    - invalid values (negative, NaN/inf, non-numeric, bool, ints too large for
      a float) and naive starts;
    - readings whose hour is at or before `after` (the last row already
      written): a sub-hour reading in an hour already written is dropped,
      never re-added to it, so re-imports never double count;
    - a reading, or a whole hour, whose addition would make the hour's value or
      the running sum non-finite (no cap: only overflow is guarded).
    An invalid `start_sum` (negative, NaN/inf, non-numeric) gives no rows.
    """
    if not _valid(start_sum):
        return []
    hours: dict[datetime, float] = {}
    for reading in readings:
        if not _valid(reading.value):
            continue
        hour = _hour(reading.start)
        if hour is None or (after is not None and hour <= after):
            continue
        value = hours.get(hour, 0.0) + float(reading.value)
        if math.isfinite(value):
            hours[hour] = value

    rows: list[StatisticData] = []
    total = float(start_sum)
    for hour in sorted(hours):
        if not math.isfinite(total + hours[hour]):
            continue
        total += hours[hour]
        rows.append(StatisticData(start=hour, state=hours[hour], sum=total))
    return rows


def cost_rows(
    rows: list[StatisticData], price: float, start_sum: float
) -> list[StatisticData]:
    """Cost rows (state = consumption x price) on the same hours, sum from `start_sum`.

    An invalid `price` or `start_sum` (negative, NaN/inf, non-numeric) gives no
    rows; a 0 price is valid. A row whose cost would make the sum non-finite is
    dropped.
    """
    if not _valid(price) or not _valid(start_sum):
        return []
    out: list[StatisticData] = []
    total = float(start_sum)
    for row in rows:
        cost = row["state"] * float(price)
        if not math.isfinite(total + cost):
            continue
        total += cost
        out.append(StatisticData(start=row["start"], state=cost, sum=total))
    return out


# --- Importer ------------------------------------------------------------------

_UNIT = {Utility.ELECTRICITY: UnitOfEnergy.KILO_WATT_HOUR, Utility.GAS: UnitOfVolume.CUBIC_METERS}
_UTILITY_NAME = {Utility.ELECTRICITY: "Luce", Utility.GAS: "Gas"}
# Contract price units usable for the cost (gas: EUR/Smc used as EUR/m³).
_PRICE_UNITS = {Utility.ELECTRICITY: {"kWh"}, Utility.GAS: {"Smc", "m³"}}
_UNAVAILABLE = object()
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
# History calls per supply in a reimport (Plenitude gives 31 days per call).
_REIMPORT_CALLS = 60
_SAME = 1e-9  # an hour's value counts as unchanged within this
_STORE_VERSION = 1


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, dict[str, float | None]]]:
    return Store(hass, _STORE_VERSION, f"{DOMAIN}.statistics.{entry_id}")


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Forget the prices of a removed entry (its statistics are kept)."""
    await _store(hass, entry_id).async_remove()


class StatisticsImporter:
    """Writes consumption and energy cost statistics after each update.

    Price rules: a supply's first price (its cost series has no rows in the
    recorder yet) also costs the consumption already written; a changed price
    applies to the hours imported from then on; a removed price (Plenitude option
    cleared, or a readable contract without a usable price) stops the cost
    series. A contract block in error keeps its last good contract, whose price
    is used. When no contract is known yet (e.g. after a restart) but a price is
    expected, an active supply waits for a later cycle, so its hours still get
    their cost; a closed one is imported without cost.

    The Store keeps, per supply key, the price used at the last import:
    `{supply_key: {"price": float | None}}`; it tells when a price is expected.
    """

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self._hass = hass
        self._entry = entry
        self._store = _store(hass, entry.entry_id)
        self._prices: dict[str, dict[str, float | None]] = {}
        self._loaded = False
        self._task: asyncio.Task[None] | None = None
        # Supplies waiting for a readable price, so the warning is logged once.
        self._postponed: set[str] = set()
        # One import or reimport at a time: a reimport rewrites the sums the
        # next import continues from.
        self._lock = asyncio.Lock()

    @callback
    def async_schedule(self, coordinator: BillPulseCoordinator) -> None:
        """Run an import in the background, unless one is still running."""
        if self._task is not None and not self._task.done():
            return
        self._task = self._entry.async_create_background_task(
            self._hass, self._async_run_safe(coordinator), f"{DOMAIN} statistics import"
        )

    async def _async_run_safe(self, coordinator: BillPulseCoordinator) -> None:
        try:
            await self.async_run(coordinator)
        except Exception:  # noqa: BLE001 - never affects the update; no exception text
            _LOGGER.warning("%s: energy statistics import failed", coordinator.provider.NAME)

    async def async_run(self, coordinator: BillPulseCoordinator) -> None:
        """Import every included electricity and gas supply of the last update."""
        if "recorder" not in self._hass.config.components:
            return
        async with self._lock:
            await self._async_run(coordinator)

    def _supplies(self, coordinator: BillPulseCoordinator) -> Iterable[tuple[SupplySnapshot, str, str]]:
        """Included electricity and gas supplies with their statistic ids, collisions skipped."""
        provider = coordinator.provider
        seen: set[str] = set()
        # coordinator.data holds only the supplies not excluded in the options.
        for snapshot in (coordinator.data or {}).values():
            supply = snapshot.supply
            if supply.utility not in _UNIT:
                continue
            try:
                ids = statistic_id(supply.key, "consumption"), statistic_id(supply.key, "cost")
            except ValueError:
                _LOGGER.warning("%s %s: no statistic id for this supply", provider.NAME, supply.utility)
                continue
            if ids[0] in seen:
                _LOGGER.warning(
                    "%s %s: another supply has the same statistic id, skipped",
                    provider.NAME, supply.utility,
                )
                continue
            seen.add(ids[0])
            yield snapshot, *ids

    async def _async_run(self, coordinator: BillPulseCoordinator) -> None:
        if not self._loaded:
            self._prices = await self._store.async_load() or {}
            self._loaded = True
        provider = coordinator.provider
        changed = False
        for snapshot, *ids in self._supplies(coordinator):
            supply = snapshot.supply
            try:
                changed |= await self._async_import(provider, snapshot, *ids)
            except BlockNotSupported:
                continue
            except Exception:  # noqa: BLE001 - confined to this supply, no exception text
                level = logging.DEBUG if supply.status is SupplyStatus.CLOSED else logging.WARNING
                _LOGGER.log(level, "%s %s: energy statistics not imported", provider.NAME, supply.utility)
        if changed:
            await self._store.async_save(self._prices)

    def _price(self, provider: Provider, snapshot: SupplySnapshot) -> float | None | object:
        """The price to use, None when there is none, or _UNAVAILABLE when it cannot be read now."""
        supply = snapshot.supply
        value: Any
        if provider.KEY == "plenitude" and supply.utility is Utility.ELECTRICITY:
            # Plenitude does not show the electricity price: only the user's option counts.
            value = self._entry.options.get(CONF_ENERGY_PRICE)
        else:
            block = snapshot.contract
            if block.status is BlockStatus.UNSUPPORTED:
                return None  # never readable: waiting would block the supply forever
            # The contract was read but its price was not: unit_price=None is not a removed price.
            if not provider.price_readable(supply):
                return _UNAVAILABLE
            # A block in error keeps its last good contract: that price still holds.
            if not isinstance(block.data, Contract):
                return _UNAVAILABLE
            value = block.data.unit_price
            if value is not None and block.data.unit not in _PRICE_UNITS[supply.utility]:
                _LOGGER.debug("%s %s: contract price unit not usable for the cost", provider.NAME, supply.utility)
                return None
        return float(value) if _valid(value) else None

    async def _last(self, sid: str) -> tuple[datetime | None, float]:
        found = await get_instance(self._hass).async_add_executor_job(
            get_last_statistics, self._hass, 1, sid, False, {"sum"}
        )
        if not found.get(sid):
            return None, 0.0
        row = found[sid][0]
        return dt_util.utc_from_timestamp(row["start"]), row["sum"] or 0.0

    async def _recorded(self, sid: str) -> list[StatisticData]:
        found = await get_instance(self._hass).async_add_executor_job(
            statistics_during_period, self._hass, _EPOCH, None, {sid}, "hour", None, {"state"}
        )
        return [
            StatisticData(start=dt_util.utc_from_timestamp(row["start"]), state=row["state"])
            for row in found.get(sid, [])
            if row.get("state") is not None
        ]

    async def _async_import(
        self, provider: Provider, snapshot: SupplySnapshot, consumption_id: str, cost_id: str
    ) -> bool:
        """Import one supply; return True when its Store entry changed."""
        supply = snapshot.supply
        price = self._price(provider, snapshot)
        after, start_sum = await self._last(consumption_id)
        cost_after, cost_sum = await self._last(cost_id)
        if price is _UNAVAILABLE:
            expected = (self._prices.get(supply.key) or {}).get("price") is not None or cost_after is not None
            # A closed supply may never show its contract again: import without cost.
            if expected and supply.status is not SupplyStatus.CLOSED:
                if supply.key not in self._postponed:
                    self._postponed.add(supply.key)
                    _LOGGER.warning(
                        "%s %s: price not readable yet, energy statistics postponed",
                        provider.NAME, supply.utility,
                    )
                return False
            price = None
        self._postponed.discard(supply.key)

        readings = await provider.async_fetch_history(supply, after)
        rows = build_rows(readings, after, start_sum)

        costed = rows
        if price is not None and cost_after is None and after is not None:
            # First price: the cost series also covers the history already written.
            costed = await self._recorded(consumption_id) + rows
        costs = []
        if price is not None:
            costs = cost_rows(
                [r for r in costed if cost_after is None or r["start"] > cost_after], price, cost_sum
            )

        name = _name(provider, supply)
        if rows:
            async_add_external_statistics(
                self._hass,
                consumption_metadata(consumption_id, f"{name} – consumi", _UNIT[supply.utility]),
                rows,
            )
        if costs:
            async_add_external_statistics(
                self._hass, cost_metadata(cost_id, f"{name} – costo energia (stima)"), costs
            )

        old = self._prices.get(supply.key)
        if old == {"price": price} or (old is None and price is None):
            return False
        self._prices[supply.key] = {"price": price}
        return True


    # --- Reimport --------------------------------------------------------------

    async def async_reimport(
        self, coordinator: BillPulseCoordinator, start: datetime
    ) -> dict[str, dict[str, Any]]:
        """Rewrite consumption and cost from `start` on, recomputing every later sum.

        For each supply the provider history from `start` is read first, in as
        many calls as needed; only when all of it came back are the rows
        written, in one go, so a failed read changes nothing. Hours already
        recorded that the provider does not give again keep their value. An
        hour whose value is unchanged keeps its cost (the price it was imported
        with); a new or changed hour is costed at the current price. Without a
        cost series yet nothing is costed: the first-price rule of the next
        import covers it. Returns, per consumption statistic id, what was done.
        """
        if "recorder" not in self._hass.config.components:
            return {}
        start = _hour(start) or start
        results: dict[str, dict[str, Any]] = {}
        async with self._lock:
            if not self._loaded:
                self._prices = await self._store.async_load() or {}
                self._loaded = True
            provider = coordinator.provider
            for snapshot, consumption_id, cost_id in self._supplies(coordinator):
                supply = snapshot.supply
                try:
                    results[consumption_id] = await self._async_reimport(
                        provider, snapshot, consumption_id, cost_id, start
                    )
                except BlockNotSupported:
                    results[consumption_id] = {"result": "not_supported"}
                except Exception:  # noqa: BLE001 - confined to this supply, no exception text
                    _LOGGER.warning("%s %s: energy statistics not reimported", provider.NAME, supply.utility)
                    results[consumption_id] = {"result": "failed"}
            # The next import must read the rewritten sums.
            await get_instance(self._hass).async_block_till_done()
        return results

    async def _history_from(self, provider: Provider, supply: Supply, start: datetime) -> list[Reading]:
        """Every reading from `start` on, asking again after the last hour returned."""
        after = start - timedelta(hours=1)
        readings: list[Reading] = []
        for _ in range(_REIMPORT_CALLS):
            batch = [
                r for r in await provider.async_fetch_history(supply, after)
                if (hour := _hour(r.start)) is not None and hour > after
            ]
            if not batch:
                break
            readings.extend(batch)
            after = max(_hour(r.start) for r in batch)  # type: ignore[type-var]
        return readings

    async def _states(self, sid: str, start: datetime) -> tuple[float, dict[datetime, float]]:
        """The sum before `start`, and the recorded state of each hour from `start` on."""
        found = await get_instance(self._hass).async_add_executor_job(
            statistics_during_period, self._hass, _EPOCH, None, {sid}, "hour", None, {"state", "sum"}
        )
        before, states = 0.0, {}
        for row in found.get(sid, []):
            hour = dt_util.utc_from_timestamp(row["start"])
            if hour < start:
                before = row.get("sum") or 0.0
            elif row.get("state") is not None:
                states[hour] = row["state"]
        return before, states

    async def _async_reimport(
        self, provider: Provider, snapshot: SupplySnapshot, consumption_id: str, cost_id: str, start: datetime
    ) -> dict[str, Any]:
        supply = snapshot.supply
        price = self._price(provider, snapshot)
        if price is _UNAVAILABLE:
            return {"result": "price_not_readable"}
        fetched = {
            row["start"]: row["state"]
            for row in build_rows(await self._history_from(provider, supply, start), start - timedelta(hours=1), 0.0)
        }
        before, old = await self._states(consumption_id, start)
        merged = {**old, **fetched}
        if not merged:
            return {"result": "no_data"}
        changed = {h for h, v in fetched.items() if h not in old or abs(old[h] - v) > _SAME}

        rows = []
        total = before
        for hour in sorted(merged):
            total += merged[hour]
            rows.append(StatisticData(start=hour, state=merged[hour], sum=total))

        costs = []
        if (await self._last(cost_id))[0] is not None:
            cost_before, old_cost = await self._states(cost_id, start)
            cost_total = cost_before
            for hour in sorted(merged):
                if hour in changed:
                    if price is None:
                        continue
                    cost = merged[hour] * float(price)  # type: ignore[arg-type]
                elif hour in old_cost:
                    cost = old_cost[hour]
                else:
                    continue
                cost_total += cost
                costs.append(StatisticData(start=hour, state=cost, sum=cost_total))

        name = _name(provider, supply)
        async_add_external_statistics(
            self._hass, consumption_metadata(consumption_id, f"{name} – consumi", _UNIT[supply.utility]), rows
        )
        if costs:
            async_add_external_statistics(
                self._hass, cost_metadata(cost_id, f"{name} – costo energia (stima)"), costs
            )
        old_total = before + sum(old.values())
        return {
            "result": "rewritten",
            "hours": len(rows),
            "changed_hours": len(changed),
            "change": round(total - old_total, 6),
        }


def _name(provider: Provider, supply: Supply) -> str:
    index = f" {supply.index}" if supply.index > 1 else ""
    return f"{provider.NAME} {_UTILITY_NAME[supply.utility]}{index}"
