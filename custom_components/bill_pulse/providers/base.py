"""Common interface every provider adapter implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, ClassVar

import aiohttp

from ..models import Bill, Consumption, Contract, Reading, Supply


class ProviderError(Exception):
    """A request failed for a reason that may not repeat (network, odd response)."""


class ProviderAuthError(ProviderError):
    """The provider rejected the credentials; they will not work until the user acts."""


class OtpRejected(ProviderError):
    """The provider refused the one-time code; a new login is needed for another code."""


class OtpExpired(ProviderError):
    """The one-time code step is over (code or login session expired); start the login again."""


class BlockNotSupported(Exception):
    """The provider does not offer this block (consumption, contract or bill)."""


@dataclass(frozen=True)
class AuthField:
    key: str
    secret: bool


class Provider(ABC):
    KEY: ClassVar[str]
    NAME: ClassVar[str]
    AUTH_FIELDS: ClassVar[tuple[AuthField, ...]] = ()
    POLL_INTERVAL: ClassVar[timedelta] = timedelta(hours=6)
    # True: the provider keeps a login in cookies and needs a client session
    # (cookie jar) of its own instead of the one Home Assistant shares.
    OWN_SESSION: ClassVar[bool] = False
    # True: the login needs a one-time code; the config flow calls
    # async_start_login, asks for the code, then async_complete_login.
    OTP: ClassVar[bool] = False

    def __init__(self, session: aiohttp.ClientSession, credentials: dict[str, str]) -> None:
        self._session = session
        self._credentials = credentials
        # Called with the new stored_credentials() when they change at runtime
        # (e.g. a rotated refresh token); set by the integration.
        self.on_credentials_update: Callable[[dict[str, str]], None] | None = None

    def stored_credentials(self) -> dict[str, str]:
        """Return the credentials to keep in the config entry (a provider may store less)."""
        return dict(self._credentials)

    @abstractmethod
    async def async_validate(self) -> str:
        """Log in and return a stable account id (used for the entry unique_id)."""

    async def async_start_login(self) -> None:
        """Start a login that sends a one-time code to the user (OTP providers only)."""
        raise NotImplementedError

    async def async_complete_login(self, code: str) -> str:
        """Finish the login with the one-time code and return the account id, as async_validate."""
        raise NotImplementedError

    @abstractmethod
    async def async_list_supplies(self) -> list[Supply]:
        """Return every supply of the account, closed ones included."""

    @abstractmethod
    async def async_fetch_consumption(self, supply: Supply) -> Consumption: ...

    @abstractmethod
    async def async_fetch_contract(self, supply: Supply) -> Contract: ...

    @abstractmethod
    async def async_fetch_bill(self, supply: Supply) -> Bill: ...

    async def async_fetch_history(self, supply: Supply, after: datetime | None) -> list[Reading]:
        """Return final consumption readings after `after` (None: from the start), for statistics."""
        raise BlockNotSupported

    def cache_state(self) -> dict[str, Any] | None:
        """JSON-serialisable state worth keeping across restarts (None: nothing to keep).

        Saved by the integration after each update and given back to
        restore_cache() on the next load. Never credentials or provider ids.
        """
        return None

    def restore_cache(self, state: dict[str, Any]) -> None:
        """Take back what cache_state() returned before a restart; ignore what cannot be read."""

    def price_readable(self, supply: Supply) -> bool:
        """False when this update's contract could not read the supply's price.

        The contract then carries unit_price=None although a price may exist;
        the statistics importer must not take that as a removed price.
        """
        return True
