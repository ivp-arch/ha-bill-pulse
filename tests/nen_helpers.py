"""Helpers to fake the NeN backend (HTTP via aioclient_mock, Cognito via a fake class)."""

from __future__ import annotations

import json
from pathlib import Path

from botocore.exceptions import ClientError

from custom_components.bill_pulse.providers import nen

FIXTURES = Path(__file__).parent / "fixtures" / "nen"
API = nen.API_BASE_URL

# Personal-looking values present in the fixtures: they must never leak.
NEN_FIXTURE_SECRETS = [
    "Via Finta", "IT001E00000001", "IT001E00000002", "00880000000001",
    "FT-2026-000123", "FT-2025-000099", "test@example.com", "OPP-EE-1",
    "OPP-GA-1", "sup-ee-1", "sup-ga-1", "home-1", "Casa Test",
]


def load(name: str):
    return json.loads((FIXTURES / name).read_text())


class FakeCognito:
    """Stand-in for pycognito.Cognito. Behaviour is set on the class."""

    logins = 0
    error: Exception | None = None

    def __init__(self, pool_id, client_id, username=None):
        self.username = username
        self.id_token = None

    def authenticate(self, password):
        type(self).logins += 1
        if type(self).error is not None:
            raise type(self).error
        self.id_token = f"token-{type(self).logins}"


def install_fake_cognito(monkeypatch, error: Exception | None = None):
    FakeCognito.logins = 0
    FakeCognito.error = error
    monkeypatch.setattr(nen, "_make_cognito", lambda username: FakeCognito(
        nen.COGNITO_USER_POOL_ID, nen.COGNITO_CLIENT_ID, username=username))
    return FakeCognito


def rejected() -> ClientError:
    return ClientError({"Error": {"Code": "NotAuthorizedException", "Message": "x"}}, "InitiateAuth")


def mock_backend(aioclient_mock, home_contexts="home_contexts.json", fail_ee_consumption=False,
                 ga_consumptions="consumptions_ga_months.json"):
    if fail_ee_consumption:
        aioclient_mock.get(f"{API}/consumptions/b2c/global-consumptions?supplyId=sup-ee-1", status=500)
    aioclient_mock.get(f"{API}/profile/home-contexts", json=load(home_contexts))
    aioclient_mock.get(f"{API}/profile/details", json=load("profile_details.json"))
    aioclient_mock.get(f"{API}/subscriptions/contract/sub-ee-1", json=load("contract_ee.json"))
    aioclient_mock.get(f"{API}/subscriptions/contract/sub-ga-1", json=load("contract_ga.json"))
    aioclient_mock.get(f"{API}/subscriptions/contract/sub-ee-2", json=load("contract_ee.json"))
    aioclient_mock.get(f"{API}/miaproxy-auth/users/subscription-detail", json=load("subscription_detail.json"))
    aioclient_mock.get(f"{API}/consumptions/b2c/global-consumptions?supplyId=sup-ee-1", json=load("consumptions_ee_2g.json"))
    aioclient_mock.get(f"{API}/consumptions/b2c/global-consumptions?supplyId=sup-ga-1", json=load(ga_consumptions))
    aioclient_mock.get(f"{API}/consumptions/b2c/global-consumptions?supplyId=sup-ee-2", json=load("consumptions_ee_2g.json"))
    aioclient_mock.get(f"{API}/bills/details/home-1", json=load("bills.json"))
    aioclient_mock.get(f"{API}/bills/details/home-2", json={"invoices": []})


def make_provider(hass):  # noqa: D103
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    return nen.NenProvider(async_get_clientsession(hass), {"username": " Test@Example.com ", "password": "pw"})
