"""Diagnostics never leak credentials or provider ids."""

import json

from custom_components.bill_pulse.diagnostics import async_get_config_entry_diagnostics

from .nen_helpers import NEN_FIXTURE_SECRETS
from .test_sensor import setup_nen


async def test_diagnostics_redacted(hass, aioclient_mock, monkeypatch):
    entry = await setup_nen(hass, aioclient_mock, monkeypatch)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diag, default=str)
    assert "rt-stored" not in dumped
    assert diag["entry"]["data"]["refresh_token"] == "**REDACTED**"
    assert "test@example.com" not in dumped
    for secret in NEN_FIXTURE_SECRETS:
        assert secret not in dumped, secret
    assert diag["entry"]["data"]["provider"] == "nen"
    statuses = {s["label"]: s["blocks"]["consumption"]["status"] for s in diag["supplies"]}
    assert statuses == {"NeN Electricity": "ok", "NeN Gas": "ok"}


async def test_diagnostics_redact_refresh_token(hass, registered_token):
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.bill_pulse.const import DOMAIN

    from .conftest import TOKEN_DATA

    entry = MockConfigEntry(domain=DOMAIN, unique_id="faketoken_account-1", data=TOKEN_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diag = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diag, default=str)
    assert "rt-old" not in dumped
    assert "u@example.com" not in dumped
    assert diag["entry"]["data"]["email"] == "**REDACTED**"
    assert diag["entry"]["data"]["refresh_token"] == "**REDACTED**"


async def test_diagnostics_include_the_month_to_date(hass, aioclient_mock, monkeypatch):
    entry = await setup_nen(hass, aioclient_mock, monkeypatch)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert all("consumption_to_date" in s for s in diag["supplies"])
