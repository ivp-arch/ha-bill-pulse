"""Common interface every provider adapter implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import timedelta
from typing import ClassVar

import aiohttp

from ..models import Bill, Consumption, Contract, Supply


class ProviderError(Exception):
    """A request failed for a reason that may not repeat (network, odd response)."""


class ProviderAuthError(ProviderError):
    """The provider rejected the credentials; they will not work until the user acts."""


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

    def __init__(self, session: aiohttp.ClientSession, credentials: dict[str, str]) -> None:
        self._session = session
        self._credentials = credentials

    @abstractmethod
    async def async_validate(self) -> str:
        """Log in and return a stable account id (used for the entry unique_id)."""

    @abstractmethod
    async def async_list_supplies(self) -> list[Supply]:
        """Return every supply of the account, closed ones included."""

    @abstractmethod
    async def async_fetch_consumption(self, supply: Supply) -> Consumption: ...

    @abstractmethod
    async def async_fetch_contract(self, supply: Supply) -> Contract: ...

    @abstractmethod
    async def async_fetch_bill(self, supply: Supply) -> Bill: ...
