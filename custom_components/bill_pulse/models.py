"""Provider-independent data models (standard library only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any


class Utility(StrEnum):
    ELECTRICITY = "electricity"
    GAS = "gas"
    INTERNET = "internet"


class SupplyStatus(StrEnum):
    ACTIVE = "active"
    CLOSED = "closed"


class Granularity(StrEnum):
    HOUR = "hour"
    DAY = "day"
    MONTH = "month"


class BillStatus(StrEnum):
    PAID = "paid"
    UNPAID = "unpaid"
    OVERDUE = "overdue"
    # Paid by direct debit, the debit still to come (on the due date).
    SCHEDULED = "scheduled"
    UNKNOWN = "unknown"


class BlockStatus(StrEnum):
    OK = "ok"
    ERROR = "error"
    UNSUPPORTED = "unsupported"
    PENDING = "pending"


@dataclass(frozen=True)
class Supply:
    """One electricity or gas supply.

    `key` is the provider's stable, non-personal id. `private_ref` holds the
    ids the provider needs for its calls (POD/PDR, home ids...): never exposed.
    """

    key: str
    utility: Utility
    status: SupplyStatus
    provider: str
    label: str
    # 1 for the first supply of a utility on the account, 2 for the second...
    index: int = 1
    private_ref: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


@dataclass(frozen=True)
class MonthToDate:
    """Consumption of the month in progress, up to the last day the provider published."""

    value: float
    unit: str
    period: str  # "YYYY-MM"
    through: date


@dataclass(frozen=True)
class Consumption:
    value: float | None
    unit: str
    period: str | None
    granularity: Granularity
    tou: dict[str, float] | None = None
    # True when the provider gives its own estimate instead of a meter reading.
    estimated: bool = False
    # Share of each time band over the total, in percent with one decimal.
    tou_share: dict[str, float] | None = None
    # The month in progress so far (only providers that publish daily values).
    to_date: MonthToDate | None = None


@dataclass(frozen=True)
class Reading:
    """Consumption of one final period, at the time it happened.

    `start` is aware; a monthly value starts at local midnight of the month's
    first day. `value` should be finite and >= 0: invalid values are dropped
    when building statistics, never imported.
    """

    start: datetime
    value: float
    granularity: Granularity


@dataclass(frozen=True)
class Contract:
    offer_name: str | None
    unit_price: float | None
    fixed_fee_monthly: float | None
    monthly_installment: float | None
    annual_cap: float | None
    end_date: date | None
    unit: str | None = None  # unit of unit_price and annual_cap, e.g. "kWh"
    price_type: str | None = None  # "fixed" | "variable"
    # Variable offers: EUR per unit added to the index (unit_price is then None).
    price_spread: float | None = None


@dataclass(frozen=True)
class NextBill:
    """The provider's forecast of the next bill."""

    amount: float | None
    date: date | None


@dataclass(frozen=True)
class Bill:
    amount: float | None
    currency: str
    issue_date: date | None
    due_date: date | None
    status: BillStatus
    next: NextBill | None = None


@dataclass(frozen=True)
class Block:
    """One independently fetched block. On ERROR, `data`/`updated_at` keep the last success."""

    status: BlockStatus
    data: Any | None
    updated_at: datetime | None


@dataclass(frozen=True)
class SupplySnapshot:
    supply: Supply
    consumption: Block
    contract: Block
    bill: Block

    def blocks(self) -> dict[str, Block]:
        return {"consumption": self.consumption, "contract": self.contract, "bill": self.bill}
