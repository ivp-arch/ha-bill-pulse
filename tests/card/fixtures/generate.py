"""Generate the card test fixtures from the attribute contract.

Run from the repo root: python tests/card/fixtures/generate.py
Writes home.json, edge.json, variable.json and bands.json next to this file (deterministic output).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from custom_components.bill_pulse import contract  # noqa: E402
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

OUT = Path(__file__).resolve().parent
GENERATED_ON = "2026-11-29"  # fixed so reruns are deterministic
NOW = datetime(2026, 11, 13, 7, 10, tzinfo=UTC)
STALE = datetime(2026, 11, 11, 7, 10, tzinfo=UTC)


def ok(data, at=NOW):
    return Block(BlockStatus.OK, data, at)


def error(data=None, at=None):
    return Block(BlockStatus.ERROR, data, at)


UNSUPPORTED = Block(BlockStatus.UNSUPPORTED, None, None)
NO_BILL = ok(None)


def supply(utility, index=1, status=SupplyStatus.ACTIVE, provider="nen"):
    name = {"octopus": "Octopus", "plenitude": "Plenitude"}.get(provider, "NeN")
    label = f"{name} {'Electricity' if utility is Utility.ELECTRICITY else 'Gas'}"
    if index > 1:
        label += f" {index}"
    return Supply(
        key=f"{utility}-{index}", utility=utility, status=status, provider=provider, label=label, index=index
    )


def contract_data(offer=None, price=None, fee=None, installment=None, cap=None, end=None, unit=None):
    return Contract(offer, price, fee, installment, cap, end, unit)


def entity(snapshot, state=None):
    return {
        "state": state or contract.summary_state(snapshot),
        "attributes": contract.summary_attributes(snapshot),
    }


ELEC, GAS = Utility.ELECTRICITY, Utility.GAS

home = {
    "sensor.home_luce_riepilogo": entity(
        SupplySnapshot(
            supply(ELEC),
            ok(Consumption(7.2, "kWh", "2026-11-30", Granularity.DAY)),
            ok(contract_data("Tre", 0.4265, None, 98.55, None, date(2027, 12, 1), "kWh")),
            ok(Bill(62.40, "EUR", date(2026, 11, 15), date(2026, 12, 3), BillStatus.UNPAID)),
        )
    ),
    "sensor.home_luce_2_riepilogo": entity(
        SupplySnapshot(
            supply(ELEC, 2),
            error(Consumption(6.1, "kWh", "2026-11-11", Granularity.DAY), STALE),
            UNSUPPORTED,
            ok(Bill(41.00, "EUR", date(2026, 10, 15), date(2026, 11, 3), BillStatus.PAID)),
        )
    ),
    "sensor.home_gas_riepilogo": entity(
        SupplySnapshot(
            supply(GAS),
            ok(Consumption(12.21, "m³", "2025-12", Granularity.MONTH, estimated=True)),
            ok(contract_data("Uno", 0.44, end=date(2026, 11, 1), unit="m³")),
            ok(Bill(37.32, "EUR", date(2026, 1, 15), date(2026, 1, 30), BillStatus.PAID)),
        )
    ),
    "sensor.old_luce_riepilogo": entity(
        SupplySnapshot(
            supply(ELEC, status=SupplyStatus.CLOSED),
            error(),
            ok(contract_data("Due", 0.30, end=date(2025, 12, 1), unit="kWh")),
            NO_BILL,
        )
    ),
    "sensor.old_gas_riepilogo": entity(
        SupplySnapshot(
            supply(GAS, status=SupplyStatus.CLOSED),
            error(),
            ok(contract_data()),
            NO_BILL,
        )
    ),
}

auth = entity(
    SupplySnapshot(
        supply(ELEC),
        ok(Consumption(4.8, "kWh", "2026-11-12", Granularity.DAY)),
        ok(contract_data("Tre", 0.4265, None, 98.55, None, date(2027, 12, 1), "kWh")),
        ok(Bill(62.40, "EUR", date(2026, 11, 15), date(2026, 12, 3), BillStatus.UNPAID)),
    ),
    state="auth_required",
)

edge = {
    "sensor.auth_riepilogo": auth,
    "sensor.empty_riepilogo": entity(SupplySnapshot(supply(GAS), ok(None), ok(None), ok(None))),
    "sensor.stale_riepilogo": entity(
        SupplySnapshot(
            supply(ELEC),
            error(Consumption(5.0, "kWh", "2026-11-10", Granularity.DAY), STALE),
            error(contract_data(price=0.25, unit="kWh"), STALE),
            error(None, STALE),
        )
    ),
    "sensor.gone_riepilogo": {"state": "unavailable", "attributes": {}},
}


variable = {
    "sensor.octopus_gas_riepilogo": entity(
        SupplySnapshot(
            supply(GAS, provider="octopus"),
            ok(Consumption(10.0, "m³", "2026-10", Granularity.MONTH)),
            ok(
                Contract(
                    "Octopus Flex Gas",
                    None,
                    7.0,
                    None,
                    None,
                    None,
                    "Smc",
                    price_type="variable",
                    price_spread=0.06,
                )
            ),
            ok(Bill(41.88, "EUR", date(2026, 11, 5), date(2026, 11, 25), BillStatus.PAID)),
        )
    ),
}


# Monthly electricity with time bands, as the Plenitude adapter reports it.
bands = {
    "sensor.plenitude_luce_riepilogo": entity(
        SupplySnapshot(
            supply(ELEC, provider="plenitude"),
            ok(
                Consumption(
                    248.623,
                    "kWh",
                    "2026-10",
                    Granularity.MONTH,
                    tou={"F1": 104.123, "F2": 77.5, "F3": 67.0},
                    tou_share={"F1": 41.9, "F2": 31.2, "F3": 26.9},
                )
            ),
            ok(Contract("Fixa Time", None, None, None, None, date(2027, 9, 30), "kWh", price_type="fixed")),
            ok(None),
        )
    ),
}


def write(name, entities):
    data = {
        "_source": {
            "contract_version": contract.CONTRACT_VERSION,
            "date": GENERATED_ON,
            "generated_by": "tests/card/fixtures/generate.py",
        },
        **entities,
    }
    (OUT / f"{name}.json").write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    write("home", home)
    write("edge", edge)
    write("variable", variable)
    write("bands", bands)
