"""Block-based coordinator."""

import logging

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.bill_pulse.const import CONF_EXCLUDED, DOMAIN
from custom_components.bill_pulse.coordinator import BillPulseCoordinator
from custom_components.bill_pulse.models import BlockStatus


def make_coordinator(hass, provider, options=None):
    entry = MockConfigEntry(domain=DOMAIN, data={"provider": "fake"}, options=options or {})
    entry.add_to_hass(hass)
    return BillPulseCoordinator(hass, entry, provider)


async def test_all_blocks_ok(hass, fake_provider):
    coordinator = make_coordinator(hass, fake_provider)
    data = await coordinator._async_update_data()
    assert set(data) == {"ee1", "ga1"}
    assert all(b.status is BlockStatus.OK for b in data["ee1"].blocks().values())
    assert data["ee1"].consumption.updated_at is not None


async def test_partial_failure_keeps_other_blocks(hass, fake_provider):
    fake_provider.fail_consumption = True
    data = await make_coordinator(hass, fake_provider)._async_update_data()
    s = data["ee1"]
    assert s.consumption.status is BlockStatus.ERROR
    assert s.contract.status is BlockStatus.OK and s.bill.status is BlockStatus.OK


async def test_failed_block_keeps_last_good_value(hass, fake_provider):
    coordinator = make_coordinator(hass, fake_provider)
    await coordinator.async_refresh()
    first = coordinator.data["ee1"].consumption
    fake_provider.fail_consumption = True
    fake_provider.consumption_value = 99.0
    await coordinator.async_refresh()
    second = coordinator.data["ee1"].consumption
    assert second.status is BlockStatus.ERROR
    assert second.data == first.data and second.data.value == 3.5
    assert second.updated_at == first.updated_at


async def test_unsupported_block(hass, fake_provider):
    fake_provider.bill_unsupported = True
    data = await make_coordinator(hass, fake_provider)._async_update_data()
    assert data["ee1"].bill.status is BlockStatus.UNSUPPORTED
    assert data["ee1"].bill.data is None


async def test_all_blocks_failing_raises_update_failed(hass, fake_provider):
    fake_provider.fail_all_blocks = True
    with pytest.raises(UpdateFailed):
        await make_coordinator(hass, fake_provider)._async_update_data()


async def test_list_failure_raises_update_failed(hass, fake_provider):
    fake_provider.fail_list = True
    with pytest.raises(UpdateFailed):
        await make_coordinator(hass, fake_provider)._async_update_data()


async def test_auth_error_starts_reauth(hass, fake_provider):
    fake_provider.auth_fail = True
    with pytest.raises(ConfigEntryAuthFailed):
        await make_coordinator(hass, fake_provider)._async_update_data()


async def test_excluded_supply_is_skipped(hass, fake_provider):
    coordinator = make_coordinator(hass, fake_provider, options={CONF_EXCLUDED: ["ga1"]})
    data = await coordinator._async_update_data()
    assert set(data) == {"ee1"}


async def test_warning_log_has_no_ids(hass, fake_provider, caplog):
    caplog.set_level(logging.WARNING)
    fake_provider.fail_consumption = True
    await make_coordinator(hass, fake_provider)._async_update_data()
    assert "consumption" in caplog.text
    assert fake_provider.SECRET_ID not in caplog.text


def test_poll_interval_from_provider(hass, fake_provider):
    assert make_coordinator(hass, fake_provider).update_interval == fake_provider.POLL_INTERVAL


async def test_unexpected_parse_error_is_block_error(hass, fake_provider):
    async def broken(supply):
        return None.get("x")  # AttributeError, as from an unexpected JSON shape

    fake_provider.async_fetch_contract = broken
    data = await make_coordinator(hass, fake_provider)._async_update_data()
    assert data["ee1"].contract.status is BlockStatus.ERROR
    assert data["ee1"].consumption.status is BlockStatus.OK


async def test_closed_supplies_failures_do_not_fail_update(hass):
    from .conftest import FakeProvider

    class AllClosed(FakeProvider):
        all_closed = True

    provider = AllClosed()
    provider.fail_all_blocks = True
    data = await make_coordinator(hass, provider)._async_update_data()
    assert set(data) == {"ee1", "ga1"}


async def test_closed_supply_failure_logs_debug_not_warning(hass, caplog):
    from .conftest import FakeProvider

    class AllClosed(FakeProvider):
        all_closed = True

    caplog.set_level(logging.DEBUG, logger="custom_components.bill_pulse")
    provider = AllClosed()
    provider.fail_consumption = True
    await make_coordinator(hass, provider)._async_update_data()
    records = [r for r in caplog.records if "consumption block unavailable" in r.getMessage()]
    assert records
    assert all(r.levelno == logging.DEBUG for r in records)
    assert provider.SECRET_ID not in caplog.text
