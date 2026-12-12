"""One coordinator per account: supplies, then three independent blocks each."""

from __future__ import annotations

import logging
from dataclasses import replace
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import CONF_EXCLUDED, DOMAIN
from .models import Block, BlockStatus, Supply, SupplySnapshot, SupplyStatus
from .providers.base import BlockNotSupported, Provider, ProviderAuthError, ProviderError

if TYPE_CHECKING:
    from .statistics import StatisticsImporter

_LOGGER = logging.getLogger(__name__)

# Raised by adapters when a response has an unexpected shape.
_PARSE_ERRORS = (TypeError, AttributeError, KeyError, ValueError, IndexError)


class BillPulseCoordinator(DataUpdateCoordinator[dict[str, SupplySnapshot]]):
    """Fetch supplies and their consumption, contract and bill blocks."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, provider: Provider) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{provider.KEY}",
            update_interval=provider.POLL_INTERVAL,
        )
        self.provider = provider
        # Every supply of the account, excluded ones included (options flow).
        self.supplies: list[Supply] = []
        # Set up after the first refresh; used by the reimport_statistics service.
        self.statistics: StatisticsImporter | None = None

    async def _async_update_data(self) -> dict[str, SupplySnapshot]:
        try:
            supplies = await self.provider.async_list_supplies()
        except ProviderAuthError as err:
            raise ConfigEntryAuthFailed("credentials rejected") from err
        except (ProviderError, *_PARSE_ERRORS) as err:
            raise UpdateFailed(f"{self.provider.NAME}: supplies unavailable") from err

        self.supplies = supplies
        excluded = set(self.config_entry.options.get(CONF_EXCLUDED, []))
        previous = self.data or {}
        result: dict[str, SupplySnapshot] = {}
        supported = ok = 0

        for supply in supplies:
            if supply.key in excluded:
                continue
            old = previous.get(supply.key)
            # Consumption first: some providers derive contract fields from it.
            fetchers: list[tuple[str, Callable[[Supply], Awaitable[Any]]]] = [
                ("consumption", self.provider.async_fetch_consumption),
                ("contract", self.provider.async_fetch_contract),
                ("bill", self.provider.async_fetch_bill),
            ]
            blocks: dict[str, Block] = {}
            for name, fetch in fetchers:
                blocks[name] = await self._fetch_block(supply, name, fetch, old)
                # Only active supplies decide whether the whole update failed:
                # an account with closed supplies only must still load.
                if supply.status is SupplyStatus.CLOSED:
                    continue
                if blocks[name].status is not BlockStatus.UNSUPPORTED:
                    supported += 1
                    ok += blocks[name].status is BlockStatus.OK
            result[supply.key] = SupplySnapshot(supply, **blocks)

        if supported and not ok:
            raise UpdateFailed(f"{self.provider.NAME}: no data block available")
        return result

    async def _fetch_block(
        self,
        supply: Supply,
        name: str,
        fetch: Callable[[Supply], Awaitable[Any]],
        old: SupplySnapshot | None,
    ) -> Block:
        try:
            return Block(BlockStatus.OK, await fetch(supply), dt_util.utcnow())
        except BlockNotSupported:
            return Block(BlockStatus.UNSUPPORTED, None, None)
        except ProviderAuthError as err:
            raise ConfigEntryAuthFailed("credentials rejected") from err
        except (ProviderError, *_PARSE_ERRORS):
            # No exception text: it may contain provider ids. Closed supplies
            # often have no data left, so their failures are only debug noise.
            level = logging.DEBUG if supply.status is SupplyStatus.CLOSED else logging.WARNING
            _LOGGER.log(
                level,
                "%s %s: %s block unavailable, keeping last value",
                self.provider.NAME, supply.utility, name,
            )
            last = old.blocks()[name] if old else None
            return Block(
                BlockStatus.ERROR,
                _without_past_month(last.data) if last else None,
                last.updated_at if last else None,
            )


def _without_past_month(data: Any) -> Any:
    """Kept data without a month to date of a month that is over: it is no longer "in progress"."""
    to_date = getattr(data, "to_date", None)
    if to_date is not None and to_date.period != dt_util.now().strftime("%Y-%m"):
        return replace(data, to_date=None)
    return data
