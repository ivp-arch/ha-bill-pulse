"""Attribute contract v1."""

import json
from dataclasses import replace

from datetime import date

from custom_components.bill_pulse.contract import summary_attributes, summary_state
from custom_components.bill_pulse.models import Block, BlockStatus, MonthToDate, NextBill, Supply, SupplySnapshot, SupplyStatus, Utility

FORBIDDEN = {"address", "pod", "pdr", "number", "email", "holder", "contract_number"}


def test_attributes_shape_and_no_pii(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert a["contract_version"] == 1
    assert set(a) == {"contract_version", "utility", "provider", "provider_name",
                      "supply_index", "supply_label", "supply_status", "consumption", "consumption_to_date",
                      "contract", "last_bill", "next_bill", "blocks"}
    flat = json.dumps(a, default=str)
    assert not any(f'"{k}"' in flat for k in FORBIDDEN)
    assert "IT001E99999999" not in flat and "Via Finta" not in flat


def test_zero_is_kept_and_missing_is_null(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert a["consumption"]["value"] == 0.0
    assert a["contract"]["annual_cap"] is None


def test_contract_keys_include_unit(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert set(a["contract"]) == {"offer_name", "unit_price", "fixed_fee_monthly", "monthly_installment",
                                  "annual_cap", "end_date", "unit", "price_type", "price_spread"}
    assert a["contract"]["unit"] is None  # positional construction keeps unit unset
    assert a["contract"]["price_type"] is None and a["contract"]["price_spread"] is None


def test_variable_price_is_exposed(snapshot_ok):
    data = replace(snapshot_ok.contract.data, unit_price=None, price_type="variable", price_spread=0.06)
    snap = replace(snapshot_ok, contract=replace(snapshot_ok.contract, data=data))
    contract = summary_attributes(snap)["contract"]
    assert (contract["price_type"], contract["unit_price"], contract["price_spread"]) == ("variable", None, 0.06)


def test_contract_unit_is_exposed(snapshot_ok):
    snap = replace(snapshot_ok, contract=replace(snapshot_ok.contract, data=replace(snapshot_ok.contract.data, unit="kWh")))
    assert summary_attributes(snap)["contract"]["unit"] == "kWh"


def test_dates_are_iso(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert a["contract"]["end_date"] == "2026-12-01"
    assert a["last_bill"]["due_date"] == "2026-12-03"
    assert a["blocks"]["bill"] == {"status": "ok", "updated_at": "2026-11-13T08:10:00+00:00"}


def test_state_ok(snapshot_ok):
    assert summary_state(snapshot_ok) == "ok"


def test_state_partial_when_one_block_errors(snapshot_partial):
    assert summary_state(snapshot_partial) == "partial"


def test_state_closed_wins(snapshot_closed):
    assert summary_state(snapshot_closed) == "closed"


def test_unsupported_block_does_not_make_partial(snapshot_bill_unsupported):
    assert summary_state(snapshot_bill_unsupported) == "ok"
    assert summary_attributes(snapshot_bill_unsupported)["last_bill"] is None


def test_provider_name_and_supply_index(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert a["provider"] == "nen"
    assert a["provider_name"] == "NeN"
    assert a["supply_index"] == 1
    second = replace(snapshot_ok, supply=replace(snapshot_ok.supply, index=2))
    assert summary_attributes(second)["supply_index"] == 2


def test_tou_share_is_null_by_default(snapshot_ok):
    consumption = summary_attributes(snapshot_ok)["consumption"]
    assert "tou_share" in consumption
    assert consumption["tou"] is None and consumption["tou_share"] is None


def test_tou_share_is_exposed_next_to_tou(snapshot_ok):
    tou = {"F1": 104.0, "F2": 80.5, "F3": 62.5}
    share = {"F1": 42.1, "F2": 32.6, "F3": 25.3}
    data = replace(snapshot_ok.consumption.data, tou=tou, tou_share=share)
    snap = replace(snapshot_ok, consumption=replace(snapshot_ok.consumption, data=data))
    consumption = summary_attributes(snap)["consumption"]
    assert consumption["tou"] == tou and consumption["tou_share"] == share


def test_next_bill_is_null_without_next(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert a["next_bill"] is None
    assert "next" not in a["last_bill"]


def test_next_bill_is_top_level_and_not_in_last_bill(snapshot_ok):
    bill = replace(snapshot_ok.bill.data, next=NextBill(29.9, date(2026, 12, 1)))
    snap = replace(snapshot_ok, bill=replace(snapshot_ok.bill, data=bill))
    a = summary_attributes(snap)
    assert a["next_bill"] == {"amount": 29.9, "date": "2026-12-01"}
    assert "next" not in a["last_bill"]


def test_next_bill_is_null_when_bill_data_is_none(snapshot_ok):
    snap = replace(snapshot_ok, bill=Block(BlockStatus.PENDING, None, None))
    assert summary_attributes(snap)["next_bill"] is None


def test_internet_utility_with_unsupported_consumption_is_ok(snapshot_ok):
    supply = Supply("net1", Utility.INTERNET, SupplyStatus.ACTIVE, "dimensione", "Dimensione Internet")
    snap = SupplySnapshot(supply, Block(BlockStatus.UNSUPPORTED, None, None), snapshot_ok.contract, snapshot_ok.bill)
    assert summary_attributes(snap)["utility"] == "internet"
    assert summary_state(snap) == "ok"


def test_consumption_to_date_is_null_by_default(snapshot_ok):
    a = summary_attributes(snapshot_ok)
    assert a["consumption_to_date"] is None
    assert "to_date" not in a["consumption"]


def test_consumption_to_date_is_a_top_level_attribute(snapshot_ok):
    data = replace(snapshot_ok.consumption.data, to_date=MonthToDate(41.03, "kWh", "2026-12", date(2026, 12, 7)))
    snap = replace(snapshot_ok, consumption=replace(snapshot_ok.consumption, data=data))
    a = summary_attributes(snap)
    assert a["consumption_to_date"] == {"value": 41.03, "unit": "kWh", "period": "2026-12", "through": "2026-12-07"}
    assert "to_date" not in a["consumption"]
    json.dumps(a)  # state attributes must stay JSON-serialisable


def test_consumption_to_date_is_null_without_consumption(snapshot_partial):
    assert summary_attributes(snapshot_partial)["consumption_to_date"] is None
