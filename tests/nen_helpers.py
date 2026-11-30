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
    """Stand-in for pycognito.Cognito. Behaviour is set on the class.

    ``error`` is raised by authenticate and renew_access_token; ``rotate`` (a
    string) is the refresh token a renewal hands back, None keeps the old one
    (Cognito's default). ``renewed_with`` records the refresh tokens used.
    """

    logins = 0
    renewals = 0
    error: Exception | None = None
    rotate: str | None = None
    renewed_with: list = []

    def __init__(self, pool_id, client_id, username=None, refresh_token=None):
        self.username = username
        self.refresh_token = refresh_token
        self.id_token = None

    def authenticate(self, password):
        type(self).logins += 1
        if type(self).error is not None:
            raise type(self).error
        self.id_token = f"token-{type(self).logins}"
        self.refresh_token = f"rt-{type(self).logins}"

    def renew_access_token(self):
        cls = type(self)
        cls.renewals += 1
        cls.renewed_with.append(self.refresh_token)
        if cls.error is not None:
            raise cls.error
        self.id_token = f"token-renewed-{cls.renewals}"
        if cls.rotate is not None:
            self.refresh_token = cls.rotate


def install_fake_cognito(monkeypatch, error: Exception | None = None, rotate: str | None = None):
    FakeCognito.logins = 0
    FakeCognito.renewals = 0
    FakeCognito.error = error
    FakeCognito.rotate = rotate
    FakeCognito.renewed_with = []
    monkeypatch.setattr(nen, "_make_cognito", lambda username, refresh_token=None: FakeCognito(
        nen.COGNITO_USER_POOL_ID, nen.COGNITO_CLIENT_ID, username=username, refresh_token=refresh_token))
    return FakeCognito


def rejected(code: str = "NotAuthorizedException") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "x"}}, "InitiateAuth")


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


STORED = {"username": "test@example.com", "refresh_token": "rt-stored", "signed_in_at": "2026-11-26T12:00:00+00:00"}


def make_provider(hass, credentials=None):  # noqa: D103
    """A provider as the config flow builds it (password), or from stored credentials."""
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    if credentials is None:
        credentials = {"username": " Test@Example.com ", "password": "pw"}
    return nen.NenProvider(async_get_clientsession(hass), dict(credentials))
