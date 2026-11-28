"""Diagnostics never leak credentials or provider ids."""

import json

from custom_components.bill_pulse.diagnostics import async_get_config_entry_diagnostics

from .nen_helpers import NEN_FIXTURE_SECRETS
from .test_sensor import setup_nen


async def test_diagnostics_redacted(hass, aioclient_mock, monkeypatch):
    entry = await setup_nen(hass, aioclient_mock, monkeypatch)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    dumped = json.dumps(diag, default=str)
    assert "pw" not in json.dumps(diag["entry"]["data"])
    assert "test@example.com" not in dumped
    for secret in NEN_FIXTURE_SECRETS:
        assert secret not in dumped, secret
    assert diag["entry"]["data"]["provider"] == "nen"
    statuses = {s["label"]: s["blocks"]["consumption"]["status"] for s in diag["supplies"]}
    assert statuses == {"NeN Electricity": "ok", "NeN Gas": "ok"}
