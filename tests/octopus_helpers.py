"""Fake Octopus Energy Italy (Kraken GraphQL) backend for aioclient_mock."""

from __future__ import annotations

import json
from pathlib import Path

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

from custom_components.bill_pulse.providers import octopus

FIXTURES = Path(__file__).parent / "fixtures" / "octopus"
API = octopus.API_URL

# Personal-looking values present in the fixtures: they must never leak.
OCTOPUS_FIXTURE_SECRETS = [
    "A-00000000", "a-00000000", "L-EE-00000000", "L-GA-00000000",
    "IT001E00000000", "IT001E00000002", "00880000000000", "900001", "900002",
    "test@example.com", "pw-secret", "rt-",
]


def load(name: str):
    return json.loads((FIXTURES / name).read_text())


def kraken_error(code: str, message: str = "Invalid data.") -> dict:
    """A GraphQL error as documented in the Kraken API basics guide."""
    return {"errors": [{"message": message, "extensions": {"errorCode": code}}]}


def token_response(n: int, refresh: str | None) -> dict:
    return {"data": {"obtainKrakenToken": {
        "token": f"jwt-{n}", "refreshToken": refresh, "refreshExpiresIn": 1796556613}}}


class FakeKraken:
    """Route POSTs to the GraphQL endpoint by what the body asks for.

    Each queue holds the responses to return in order; the last one repeats.
    A response is a dict (JSON body), an int (HTTP status with no GraphQL body)
    or an exception instance (raised by the transport).
    """

    def __init__(self) -> None:
        self.logins = 0
        self.refreshes = 0
        self.calls: list[tuple[str, dict]] = []  # (kind, variables)
        self.login: list = []
        self.refresh: list = []
        self.accounts: list = [load("accounts.json")]
        self.supply_points: list = [load("supply_points.json")]
        self.measurements: list = [load("measurements_ee.json")]
        self.gas_readings: list = [load("gas_readings.json")]
        self.electricity_contract: list = [load("contract_ee_lost.json")]
        self.gas_contract: list = [load("contract_ga.json")]
        # Bills by ledger number.
        self.bills: dict[str, list] = {
            "L-EE-00000000": [load("bill_ee.json")],
            "L-GA-00000000": [load("bill_ga.json")],
        }
        # Totals of the last bill by ledger number (a query of its own).
        self.bill_totals: dict[str, list] = {
            "L-EE-00000000": [load("bill_ee_totals.json")],
            "L-GA-00000000": [load("bill_ga_totals.json")],
        }

    def _next(self, queue: list, default):
        if not queue:
            return default
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def kind(self, query: str, variables: dict) -> str:
        if "obtainKrakenToken" in query:
            return "refresh" if "refreshToken" in variables else "login"
        if "viewer" in query:
            return "accounts"
        if "ElectricityContract" in query:
            return "electricity_contract"
        if "GasContract" in query:
            return "gas_contract"
        if "SupplyPoints" in query:
            return "supply_points"
        if "measurements" in query:
            return "measurements"
        if "gasMeterReadings" in query:
            return "gas_readings"
        if "totalCharges" in query:
            return "bill_totals"
        if "bills" in query:
            return "bills"
        raise AssertionError(f"unexpected query: {query}")

    async def __call__(self, method, url, data):
        body = data or {}
        variables = body.get("variables") or {}
        kind = self.kind(body.get("query", ""), variables)
        self.calls.append((kind, variables))
        if kind == "login":
            self.logins += 1
            response = self._next(self.login, token_response(self.logins, f"rt-login-{self.logins}"))
        elif kind == "refresh":
            self.refreshes += 1
            response = self._next(self.refresh, token_response(100 + self.refreshes, f"rt-refreshed-{self.refreshes}"))
        elif kind == "bills":
            response = self._next(self.bills.get(variables.get("ledgerNumber"), []), None)
        elif kind == "bill_totals":
            response = self._next(self.bill_totals.get(variables.get("ledgerNumber"), []), None)
        else:
            response = self._next(getattr(self, kind), None)
        if isinstance(response, BaseException):
            raise response
        if isinstance(response, int):
            return AiohttpClientMockResponse(method, url, status=response, text="error")
        return AiohttpClientMockResponse(method, url, json=response)


def install(aioclient_mock) -> FakeKraken:
    fake = FakeKraken()
    aioclient_mock.post(API, side_effect=fake)
    return fake


def auth_headers(aioclient_mock) -> list[str | None]:
    """The Authorization header of every request, in order."""
    return [(h or {}).get("Authorization") for _, _, _, h in aioclient_mock.mock_calls]


def make_provider(hass, credentials: dict | None = None):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    if credentials is None:
        credentials = {"email": " Test@Example.com ", "password": "pw-secret"}
    return octopus.OctopusProvider(async_get_clientsession(hass), dict(credentials))
