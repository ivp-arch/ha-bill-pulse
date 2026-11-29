"""Shared fixtures for Bill Pulse tests."""

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations in every test."""
    yield


# --- Snapshot fixtures (Task 2) -------------------------------------------

from datetime import date, datetime, timezone  # noqa: E402

from custom_components.bill_pulse.models import (  # noqa: E402
    Bill,
    BillStatus,
    Block,
    BlockStatus,
    Consumption,
    Contract,
    Granularity,
    Supply,
    SupplySnapshot,
    SupplyStatus,
    Utility,
)

NOW = datetime(2026, 11, 13, 8, 10, tzinfo=timezone.utc)


def make_supply(status=SupplyStatus.ACTIVE, utility=Utility.ELECTRICITY):
    return Supply(
        key="ee1",
        utility=utility,
        status=status,
        provider="nen",
        label="NeN Electricity",
        private_ref={"pod": "IT001E99999999", "address": "Via Finta 1"},
    )


def ok(data):
    return Block(BlockStatus.OK, data, NOW)


CONSUMPTION = Consumption(0.0, "kWh", "2026-11-12", Granularity.DAY, None)
CONTRACT = Contract("Offerta Test", 0.24, None, 27.19, None, date(2026, 12, 1))
BILL = Bill(62.4, "EUR", date(2026, 11, 1), date(2026, 12, 3), BillStatus.UNPAID)


@pytest.fixture
def snapshot_ok():
    return SupplySnapshot(make_supply(), ok(CONSUMPTION), ok(CONTRACT), ok(BILL))


@pytest.fixture
def snapshot_partial():
    return SupplySnapshot(
        make_supply(),
        Block(BlockStatus.ERROR, None, None),
        ok(CONTRACT),
        ok(BILL),
    )


@pytest.fixture
def snapshot_closed():
    return SupplySnapshot(
        make_supply(status=SupplyStatus.CLOSED),
        Block(BlockStatus.ERROR, None, None),
        ok(CONTRACT),
        ok(BILL),
    )


@pytest.fixture
def snapshot_bill_unsupported():
    return SupplySnapshot(
        make_supply(),
        ok(CONSUMPTION),
        ok(CONTRACT),
        Block(BlockStatus.UNSUPPORTED, None, None),
    )


# --- Fake provider (Task 5+) ------------------------------------------------

from custom_components.bill_pulse.providers.base import (  # noqa: E402
    AuthField,
    BlockNotSupported,
    Provider,
    ProviderAuthError,
    ProviderError,
)


class FakeProvider(Provider):
    KEY = "fake"
    NAME = "Fake"
    AUTH_FIELDS = (AuthField("username", False), AuthField("password", True))
    SECRET_ID = "IT001E-SECRET-42"
    # Class-level switches, for code paths that build their own instances.
    validate_mode: str | None = None  # None | "auth" | "connect" | "other_account"
    all_closed = False

    def __init__(self, session=None, credentials=None):
        super().__init__(session, credentials or {})
        self.fail_consumption = False
        self.fail_all_blocks = False
        self.fail_list = False
        self.auth_fail = False
        self.bill_unsupported = False
        self.consumption_value = 3.5

    def _check(self, block=None):
        if self.auth_fail:
            raise ProviderAuthError("rejected")
        if block and (self.fail_all_blocks or (block == "consumption" and self.fail_consumption)):
            raise ProviderError(f"boom for {self.SECRET_ID}")

    async def async_validate(self):
        self._check()
        mode = type(self).validate_mode
        if mode == "auth":
            raise ProviderAuthError("rejected")
        if mode == "connect":
            raise ProviderError("unreachable")
        return "account-2" if mode == "other_account" else "account-1"

    async def async_list_supplies(self):
        self._check()
        if self.fail_list:
            raise ProviderError("list failed")
        return [
            Supply("ee1", Utility.ELECTRICITY,
                   SupplyStatus.CLOSED if type(self).all_closed else SupplyStatus.ACTIVE,
                   "fake", "Fake Electricity",
                   private_ref={"pod": self.SECRET_ID}),
            Supply("ga1", Utility.GAS, SupplyStatus.CLOSED, "fake", "Fake Gas",
                   private_ref={"pdr": "PDR-SECRET"}),
        ]

    async def async_fetch_consumption(self, supply):
        self._check("consumption")
        return Consumption(self.consumption_value, "kWh", "2026-11-12", Granularity.DAY)

    async def async_fetch_contract(self, supply):
        self._check("contract")
        return CONTRACT

    async def async_fetch_bill(self, supply):
        if self.bill_unsupported:
            raise BlockNotSupported
        self._check("bill")
        return BILL


@pytest.fixture
def fake_provider():
    return FakeProvider()


@pytest.fixture
def registered_fake(monkeypatch):
    """Register a fresh FakeProvider subclass as provider "fake"."""
    from custom_components.bill_pulse.providers import PROVIDERS

    class Registered(FakeProvider):
        validate_mode = None
        all_closed = False
        list_auth_fail = False

        async def async_list_supplies(self):
            if type(self).list_auth_fail:
                raise ProviderAuthError("rejected")
            return await super().async_list_supplies()

    monkeypatch.setitem(PROVIDERS, "fake", Registered)
    return Registered


FAKE_DATA = {"provider": "fake", "username": "u@example.com", "password": "old"}


class TokenProvider(FakeProvider):
    """Stores email + a rotating refresh token, never the password."""

    KEY = "faketoken"
    NAME = "Fake Token"
    AUTH_FIELDS = (AuthField("email", False), AuthField("password", True))
    validate_mode = None

    async def async_validate(self):
        self._check()
        if "refresh_token" in self._credentials:
            raise ProviderAuthError("stale refresh token sent back")
        if type(self).validate_mode == "other_account":
            return "account-2"
        self._credentials = {"email": self._credentials["email"], "refresh_token": "rt-from-login"}
        return "account-1"

    def stored_credentials(self):
        return {"email": self._credentials["email"], "refresh_token": self._credentials["refresh_token"]}


@pytest.fixture
def registered_token(monkeypatch):
    """Register TokenProvider as provider "faketoken" (fresh subclass per test)."""
    from custom_components.bill_pulse.providers import PROVIDERS

    class Registered(TokenProvider):
        instances: list = []

        def __init__(self, session=None, credentials=None):
            super().__init__(session, credentials)
            Registered.instances.append(self)

    monkeypatch.setitem(PROVIDERS, "faketoken", Registered)
    return Registered


TOKEN_DATA = {"provider": "faketoken", "email": "u@example.com", "refresh_token": "rt-old"}
