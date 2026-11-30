"""Statistics importer against a real (in-memory) recorder."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import ClassVar

import pytest
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import (
    get_metadata,
    statistics_during_period,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from custom_components.bill_pulse.const import CONF_ENERGY_PRICE, CONF_EXCLUDED, DOMAIN
from custom_components.bill_pulse.coordinator import BillPulseCoordinator
from custom_components.bill_pulse.models import (
    BlockStatus,
    Contract,
    Granularity,
    Reading,
    Supply,
    SupplyStatus,
    Utility,
)
from custom_components.bill_pulse.providers.base import (
    BlockNotSupported,
    ProviderAuthError,
    ProviderError,
)
from custom_components.bill_pulse.statistics import StatisticsImporter

from .conftest import FAKE_DATA, FakeProvider


@pytest.fixture(autouse=True)
def mock_recorder_before_hass(async_test_recorder):
    """Prepare the recorder database before `hass` (an autouse fixture needs `hass`)."""


T0 = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)
EE_C, EE_K = "bill_pulse:ee1_consumption", "bill_pulse:ee1_cost"
GA_C, GA_K = "bill_pulse:ga1_consumption", "bill_pulse:ga1_cost"


def hours(first: int, values: list[float]) -> list[Reading]:
    return [Reading(T0 + timedelta(hours=first + i), v, Granularity.HOUR) for i, v in enumerate(values)]


class HistoryProvider(FakeProvider):
    """Returns every reading it knows, whatever `after` is (re-returned readings)."""

    def __init__(self, session=None, credentials=None):
        super().__init__(session, credentials)
        self.history: dict[str, list[Reading] | Exception] = {}
        self.calls: list[tuple[str, datetime | None]] = []
        self.contract_price: float | None = 0.24
        self.contract_unit: dict[Utility, str] = {Utility.ELECTRICITY: "kWh", Utility.GAS: "Smc"}
        self.fail_contract = False
        self.gate: asyncio.Event | None = None
        self.unreadable: set[str] = set()

    def price_readable(self, supply):
        return supply.key not in self.unreadable

    async def async_fetch_contract(self, supply):
        self._check("contract")
        if self.fail_contract:
            raise ProviderError("contract down")
        return Contract("Offerta Test", self.contract_price, None, None, None, None,
                        unit=self.contract_unit[supply.utility])

    async def async_fetch_history(self, supply, after):
        self.calls.append((supply.key, after))
        if self.gate is not None:
            await self.gate.wait()
        found = self.history.get(supply.key)
        if found is None:
            raise BlockNotSupported
        if isinstance(found, Exception):
            raise found
        return list(found)


class PlenitudeLike(HistoryProvider):
    KEY = "plenitude"
    NAME = "Eni Plenitude"


async def make(hass, provider, options=None):
    entry = MockConfigEntry(domain=DOMAIN, data={"provider": provider.KEY}, options=options or {})
    entry.add_to_hass(hass)
    coordinator = BillPulseCoordinator(hass, entry, provider)
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    return entry, coordinator


async def run(hass, entry, coordinator, importer=None):
    """One import; a new importer stands for a restart (state only from the Store)."""
    importer = importer or StatisticsImporter(hass, entry)
    await importer.async_run(coordinator)
    await async_wait_recording_done(hass)
    return importer


async def rows(hass, sid):
    found = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, EPOCH, None, {sid}, "hour", None, {"state", "sum"}
    )
    return [
        (dt_util.utc_from_timestamp(r["start"]), round(r["state"], 6), round(r["sum"], 6))
        for r in found.get(sid, [])
    ]


def at(hour):
    return T0 + timedelta(hours=hour)


async def test_rows_and_metadata_written(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": hours(0, [1, 2, 3]), "ga1": hours(0, [0.5])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 2, 3), (at(2), 3, 6)]
    assert await rows(hass, EE_K) == [(at(0), 0.24, 0.24), (at(1), 0.48, 0.72), (at(2), 0.72, 1.44)]
    assert await rows(hass, GA_C) == [(at(0), 0.5, 0.5)]
    assert await rows(hass, GA_K) == [(at(0), 0.12, 0.12)]

    meta = await get_instance(hass).async_add_executor_job(
        lambda: get_metadata(hass, statistic_source=DOMAIN)
    )
    found = {sid: (m["name"], m["unit_of_measurement"]) for sid, (_, m) in meta.items()}
    assert found == {
        EE_C: ("Fake Luce – consumi", "kWh"),
        EE_K: ("Fake Luce – costo energia (stima)", "EUR"),
        GA_C: ("Fake Gas – consumi", "m³"),
        GA_K: ("Fake Gas – costo energia (stima)", "EUR"),
    }


async def test_repeated_imports_and_restart_never_double_count(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": hours(0, [1, 2, 3])}
    entry, coordinator = await make(hass, provider)
    importer = await run(hass, entry, coordinator)

    # The provider returns the old hours again, plus two new ones.
    provider.history = {"ee1": hours(0, [1, 2, 3, 4, 5])}
    await run(hass, entry, coordinator, importer)
    assert [c for c in provider.calls if c[0] == "ee1"][-1] == ("ee1", at(2))

    # Restart: a new importer and coordinator; same readings returned again.
    coordinator2 = BillPulseCoordinator(hass, entry, provider)
    await coordinator2.async_refresh()
    await run(hass, entry, coordinator2)
    assert [c for c in provider.calls if c[0] == "ee1"][-1] == ("ee1", at(4))

    consumption = await rows(hass, EE_C)
    assert consumption == [(at(i), i + 1, s) for i, s in enumerate([1, 3, 6, 10, 15])]
    cost = await rows(hass, EE_K)
    assert [r[0] for r in cost] == [at(i) for i in range(5)]
    assert cost[-1][2] == round(15 * 0.24, 6)
    sums = [r[2] for r in cost]
    assert sums == sorted(sums)


async def test_first_price_covers_whole_history(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = None
    provider.history = {"ee1": hours(0, [1, 2, 3])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)
    assert await rows(hass, EE_K) == []

    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1, 2, 3, 4])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)  # also after a restart: first price comes from the Store
    assert await rows(hass, EE_K) == [
        (at(0), 0.2, 0.2), (at(1), 0.4, 0.6), (at(2), 0.6, 1.2), (at(3), 0.8, 2.0)
    ]


async def test_price_change_applies_from_then(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1, 1])}
    entry, coordinator = await make(hass, provider)
    importer = await run(hass, entry, coordinator)

    provider.contract_price = 0.3
    provider.history = {"ee1": hours(0, [1, 1, 1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator, importer)
    assert await rows(hass, EE_K) == [
        (at(0), 0.2, 0.2), (at(1), 0.2, 0.4), (at(2), 0.3, 0.7), (at(3), 0.3, 1.0)
    ]


async def test_price_removed_stops_cost_and_rule_survives_restart(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1, 1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    provider.contract_price = None
    provider.history = {"ee1": hours(0, [1, 1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)  # restart
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2), (at(1), 0.2, 0.4)]

    # Price back after a restart: not a first price, so no re-costing of history.
    provider.contract_price = 0.5
    provider.history = {"ee1": hours(0, [1, 1, 1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)  # restart
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2), (at(1), 0.2, 0.4), (at(3), 0.5, 0.9)]
    assert len(await rows(hass, EE_C)) == 4


async def test_plenitude_option_price_takes_precedence(recorder_mock, hass):
    provider = PlenitudeLike()
    provider.contract_price = 0.24
    provider.history = {"ee1": hours(0, [2]), "ga1": hours(0, [1])}
    entry, coordinator = await make(hass, provider, options={CONF_ENERGY_PRICE: 0.5})
    await run(hass, entry, coordinator)
    assert await rows(hass, EE_K) == [(at(0), 1.0, 1.0)]
    assert await rows(hass, GA_K) == [(at(0), 0.24, 0.24)]  # option is for electricity only
    meta = await get_instance(hass).async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids={EE_C})
    )
    assert meta[EE_C][1]["name"] == "Eni Plenitude Luce – consumi"


async def test_excluded_supply_not_updated_and_kept(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": hours(0, [1]), "ga1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    hass.config_entries.async_update_entry(entry, options={CONF_EXCLUDED: ["ga1"]})
    provider.history = {"ee1": hours(0, [1, 1]), "ga1": hours(0, [1, 1])}
    provider.calls.clear()
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)
    assert [c[0] for c in provider.calls] == ["ee1"]
    assert await rows(hass, GA_C) == [(at(0), 1, 1)]
    assert len(await rows(hass, EE_C)) == 2


async def test_errors_are_confined_per_supply(recorder_mock, hass, caplog):
    provider = HistoryProvider()
    provider.history = {"ee1": ProviderError(f"boom {FakeProvider.SECRET_ID}"), "ga1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    with caplog.at_level(logging.DEBUG):
        await run(hass, entry, coordinator)
    assert await rows(hass, EE_C) == []
    assert await rows(hass, GA_C) == [(at(0), 1, 1)]
    assert FakeProvider.SECRET_ID not in caplog.text


async def test_internet_and_colliding_supplies_skipped(recorder_mock, hass, caplog):
    class Odd(HistoryProvider):
        async def async_list_supplies(self):
            return [
                Supply("gas-1", Utility.GAS, SupplyStatus.ACTIVE, "fake", "G1"),
                Supply("gas_1", Utility.GAS, SupplyStatus.ACTIVE, "fake", "G2", index=2),
                Supply("net-1", Utility.INTERNET, SupplyStatus.ACTIVE, "fake", "N"),
            ]

    provider = Odd()
    provider.history = {k: hours(0, [1]) for k in ("gas-1", "gas_1", "net-1")}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)
    assert [c[0] for c in provider.calls] == ["gas-1"]
    assert "net" not in str(await get_instance(hass).async_add_executor_job(
        lambda: get_metadata(hass, statistic_source=DOMAIN)))
    assert "same statistic id" in caplog.text


async def test_overlapping_runs_are_skipped(recorder_mock, hass):
    provider = HistoryProvider()
    provider.history = {"ee1": hours(0, [1])}
    provider.gate = asyncio.Event()
    entry, coordinator = await make(hass, provider)
    importer = StatisticsImporter(hass, entry)
    importer.async_schedule(coordinator)
    await asyncio.sleep(0)
    importer.async_schedule(coordinator)
    provider.gate.set()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert [c[0] for c in provider.calls] == ["ee1", "ga1"]


async def test_no_import_without_recorder(hass, caplog):
    provider = HistoryProvider()
    provider.history = {"ee1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    with caplog.at_level(logging.DEBUG, logger="custom_components.bill_pulse.statistics"):
        await StatisticsImporter(hass, entry).async_run(coordinator)
    assert provider.calls == []
    assert not [r for r in caplog.records if r.name.endswith(".statistics")]


@pytest.fixture
def registered_history(monkeypatch):
    from custom_components.bill_pulse.providers import PROVIDERS

    class Registered(HistoryProvider):
        shared_history: ClassVar[dict] = {}

        def __init__(self, session=None, credentials=None):
            super().__init__(session, credentials)
            self.history = type(self).shared_history

    monkeypatch.setitem(PROVIDERS, "fake", Registered)
    return Registered


async def test_import_runs_after_setup_update(recorder_mock, hass, registered_history):
    registered_history.shared_history = {"ee1": hours(0, [1, 2])}
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 2, 3)]

    registered_history.shared_history["ee1"] = hours(0, [1, 2, 3])
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    await async_wait_recording_done(hass)
    assert (await rows(hass, EE_C))[-1] == (at(2), 3, 6)


@pytest.mark.parametrize("error", [ProviderAuthError("rejected"), ProviderError("down"), ValueError("odd")])
async def test_history_error_does_not_fail_update_or_reauth(recorder_mock, hass, registered_history, error):
    registered_history.shared_history = {"ee1": error, "ga1": error}
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake_account-1", data=FAKE_DATA)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.last_update_success
    assert hass.config_entries.flow.async_progress() == []
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data.last_update_success
    assert hass.config_entries.flow.async_progress() == []


async def test_first_price_decided_from_recorder_not_store(recorder_mock, hass, hass_storage):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1, 1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    provider.contract_price = None
    provider.history = {"ee1": hours(0, [1, 1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)

    # Store lost (entry removed and added again): the recorder still has cost rows.
    hass_storage.pop(f"{DOMAIN}.statistics.{entry.entry_id}", None)
    provider.contract_price = 0.5
    provider.history = {"ee1": hours(0, [1, 1, 1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2), (at(1), 0.2, 0.4), (at(3), 0.5, 0.9)]


async def test_price_unavailable_postpones_the_supply(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    # Restart with the contract block in error: no price, but one is expected.
    provider.fail_contract = True
    provider.history = {"ee1": hours(0, [1, 1])}
    coordinator2 = BillPulseCoordinator(hass, entry, provider)
    await coordinator2.async_refresh()
    assert coordinator2.last_update_success
    provider.calls.clear()
    await run(hass, entry, coordinator2)
    assert [c[0] for c in provider.calls] == ["ga1"]
    assert await rows(hass, EE_C) == [(at(0), 1, 1)]

    provider.fail_contract = False
    await coordinator2.async_refresh()
    await run(hass, entry, coordinator2)
    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 1, 2)]
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2), (at(1), 0.2, 0.4)]


async def test_price_unavailable_without_expected_price_imports_consumption(recorder_mock, hass):
    provider = HistoryProvider()
    provider.fail_contract = True
    provider.history = {"ee1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)
    assert await rows(hass, EE_C) == [(at(0), 1, 1)]
    assert await rows(hass, EE_K) == []


async def test_plenitude_option_cleared_is_a_removed_price(recorder_mock, hass):
    provider = PlenitudeLike()
    provider.contract_price = None
    provider.fail_contract = True  # the option alone decides for Plenitude electricity
    provider.history = {"ee1": hours(0, [1])}
    entry, coordinator = await make(hass, provider, options={CONF_ENERGY_PRICE: 0.5})
    await run(hass, entry, coordinator)

    hass.config_entries.async_update_entry(entry, options={})
    provider.history = {"ee1": hours(0, [1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator)
    assert await rows(hass, EE_C) == [(at(0), 1, 1), (at(1), 1, 2)]
    assert await rows(hass, EE_K) == [(at(0), 0.5, 0.5)]


@pytest.mark.parametrize(("utility", "unit", "costed"), [
    (Utility.ELECTRICITY, "MWh", False),
    (Utility.ELECTRICITY, None, False),
    (Utility.GAS, "m³", True),
    (Utility.GAS, "Smc", True),
    (Utility.GAS, "kWh", False),
])
async def test_contract_price_needs_a_matching_unit(recorder_mock, hass, caplog, utility, unit, costed):
    provider = HistoryProvider()
    provider.contract_unit[utility] = unit
    provider.history = {"ee1": hours(0, [1]), "ga1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    with caplog.at_level(logging.DEBUG, logger="custom_components.bill_pulse.statistics"):
        await run(hass, entry, coordinator)
    sid = EE_K if utility is Utility.ELECTRICITY else GA_K
    assert bool(await rows(hass, sid)) is costed
    assert len(await rows(hass, GA_C if utility is Utility.ELECTRICITY else EE_C)) == 1
    assert ("price unit" in caplog.text) is not costed


async def test_error_block_with_kept_contract_uses_last_price(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    importer = await run(hass, entry, coordinator)

    provider.fail_contract = True
    provider.history = {"ee1": hours(0, [1, 1])}
    await coordinator.async_refresh()
    assert coordinator.data["ee1"].contract.status is BlockStatus.ERROR
    await run(hass, entry, coordinator, importer)
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2), (at(1), 0.2, 0.4)]


async def test_closed_supply_without_readable_price_imports_consumption(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ga1": hours(0, [1])}  # ga1 is closed
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    provider.fail_contract = True
    provider.history = {"ga1": hours(0, [1, 1])}
    coordinator2 = BillPulseCoordinator(hass, entry, provider)  # restart: no kept contract
    await coordinator2.async_refresh()
    await run(hass, entry, coordinator2)
    assert await rows(hass, GA_C) == [(at(0), 1, 1), (at(1), 1, 2)]
    assert await rows(hass, GA_K) == [(at(0), 0.2, 0.2)]


async def test_postponement_logged_once_per_supply(recorder_mock, hass, caplog):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1])}
    entry, coordinator = await make(hass, provider)
    await run(hass, entry, coordinator)

    provider.fail_contract = True
    coordinator2 = BillPulseCoordinator(hass, entry, provider)
    await coordinator2.async_refresh()
    importer = StatisticsImporter(hass, entry)
    caplog.clear()
    await run(hass, entry, coordinator2, importer)
    await coordinator2.async_refresh()
    await run(hass, entry, coordinator2, importer)
    postponed = [r for r in caplog.records if "postponed" in r.getMessage()]
    assert len(postponed) == 1 and postponed[0].levelno == logging.WARNING
    assert "0.2" not in postponed[0].getMessage()


async def test_nen_price_read_failure_postpones_then_cost_continues(recorder_mock, hass, aioclient_mock, monkeypatch):
    # A failed subscription-detail read is not a removed price: the contract
    # stays fresh with unit_price=None, the active supply is postponed and its
    # cost goes on once the price is readable again.
    from pytest_homeassistant_custom_component.test_util.aiohttp import (
        AiohttpClientMockResponse,
    )

    from .nen_helpers import (
        API,
        install_fake_cognito,
        load,
        make_provider,
        mock_backend,
    )

    install_fake_cognito(monkeypatch)
    state = {"detail_down": False, "days": [("2025-11-29", "2")], "instalment": "100,00"}

    async def detail(method, url, data):
        if state["detail_down"]:
            return AiohttpClientMockResponse(method, url, status=500)
        return AiohttpClientMockResponse(method, url, json=load("subscription_detail.json"))

    async def consumptions(method, url, data):
        entries = [{"period": p, "value": v, "isMissing": False, "isPartial": False} for p, v in state["days"]]
        return AiohttpClientMockResponse(
            method, url, json={"consumptions": {"g2": {"data": entries}, "pastMonths": []}})

    async def contract(method, url, data):
        return AiohttpClientMockResponse(
            method, url, json={**load("contract_ee.json"), "subscriptionPrice": state["instalment"]})

    homes = load("home_contexts.json")
    for sub in homes[0]["subscriptions"]:
        sub["status"] = "ACTIVE"
    aioclient_mock.get(f"{API}/profile/home-contexts", json=homes)
    aioclient_mock.get(f"{API}/miaproxy-auth/users/subscription-detail", side_effect=detail)
    aioclient_mock.get(f"{API}/subscriptions/contract/sub-ee-1", side_effect=contract)
    aioclient_mock.get(f"{API}/consumptions/b2c/global-consumptions?supplyId=sup-ee-1", side_effect=consumptions)
    mock_backend(aioclient_mock)
    entry, coordinator = await make(hass, make_provider(hass))
    importer = await run(hass, entry, coordinator)
    consumption, cost = "bill_pulse:sub_ee_1_consumption", "bill_pulse:sub_ee_1_cost"
    d1 = datetime(2025, 11, 28, 23, tzinfo=UTC)  # local midnight of 2025-11-29
    assert await rows(hass, cost) == [(d1, 0.853, 0.853)]

    state.update(detail_down=True, instalment="110,00")
    state["days"].append(("2025-11-30", "1"))
    await coordinator.async_refresh()
    block = coordinator.data["sub-ee-1"].contract
    # The contract sensors still update during the failure.
    assert block.status is BlockStatus.OK
    assert (block.data.monthly_installment, block.data.unit_price) == (108.55, None)
    await run(hass, entry, coordinator, importer)
    assert await rows(hass, consumption) == [(d1, 2, 2)]  # postponed
    assert await rows(hass, cost) == [(d1, 0.853, 0.853)]

    state["detail_down"] = False
    state["days"].append(("2025-12-01", "3"))
    await coordinator.async_refresh()
    await run(hass, entry, coordinator, importer)
    assert await rows(hass, cost) == [
        (d1, 0.853, 0.853),
        (d1 + timedelta(days=1), 0.4265, 1.2795),
        (d1 + timedelta(days=2), 1.2795, 2.559),
    ]


async def test_unreadable_price_postpones_active_and_drops_cost_of_closed(recorder_mock, hass):
    provider = HistoryProvider()
    provider.contract_price = 0.2
    provider.history = {"ee1": hours(0, [1]), "ga1": hours(0, [1])}  # ga1 is closed
    entry, coordinator = await make(hass, provider)
    importer = await run(hass, entry, coordinator)

    provider.unreadable = {"ee1", "ga1"}
    provider.contract_price = None  # what a provider returns when the read failed
    provider.history = {"ee1": hours(0, [1, 1]), "ga1": hours(0, [1, 1])}
    await coordinator.async_refresh()
    await run(hass, entry, coordinator, importer)
    assert await rows(hass, EE_C) == [(at(0), 1, 1)]  # active: postponed
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2)]
    assert await rows(hass, GA_C) == [(at(0), 1, 1), (at(1), 1, 2)]  # closed: imported
    assert await rows(hass, GA_K) == [(at(0), 0.2, 0.2)]  # without cost

    provider.unreadable = set()
    provider.contract_price = 0.2
    await coordinator.async_refresh()
    await run(hass, entry, coordinator, importer)
    assert await rows(hass, EE_K) == [(at(0), 0.2, 0.2), (at(1), 0.2, 0.4)]
