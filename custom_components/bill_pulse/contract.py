"""Attribute contract v1 between the integration and the card (pure functions).

Source of truth: docs/attributes-contract.md.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime
from typing import Any

from .models import BlockStatus, SupplySnapshot, SupplyStatus
from .providers import PROVIDERS

CONTRACT_VERSION = 1


def _iso(value: Any) -> Any:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def _plain(data: Any) -> dict[str, Any] | None:
    if data is None:
        return None
    return {k: _iso(v) for k, v in asdict(data).items()}


def _last_bill(data: Any) -> dict[str, Any] | None:
    plain = _plain(data)
    if plain is not None:
        plain.pop("next", None)
    return plain


def _consumption(data: Any) -> dict[str, Any] | None:
    plain = _plain(data)
    if plain is not None:
        plain.pop("to_date", None)
    return plain


def _to_date(data: Any) -> dict[str, Any] | None:
    return _plain(getattr(data, "to_date", None))


def _next_bill(data: Any) -> dict[str, Any] | None:
    nxt = getattr(data, "next", None)
    if nxt is None:
        return None
    return {"amount": nxt.amount, "date": _iso(nxt.date)}


def _provider_name(key: str) -> str:
    cls = PROVIDERS.get(key)
    return cls.NAME if cls else key


def summary_state(s: SupplySnapshot) -> str:
    """State of the summary sensor (auth_required is decided by the sensor)."""
    if s.supply.status is SupplyStatus.CLOSED:
        return "closed"
    supported = [b for b in s.blocks().values() if b.status is not BlockStatus.UNSUPPORTED]
    ok = [b for b in supported if b.status is BlockStatus.OK]
    if len(ok) == len(supported):
        return "ok"
    if not ok:
        return "unavailable"
    return "partial"


def summary_attributes(s: SupplySnapshot) -> dict[str, Any]:
    """Attributes of the summary sensor. Never includes private_ref."""
    return {
        "contract_version": CONTRACT_VERSION,
        "utility": str(s.supply.utility),
        "provider": s.supply.provider,
        "provider_name": _provider_name(s.supply.provider),
        "supply_index": s.supply.index,
        "supply_label": s.supply.label,
        "supply_status": str(s.supply.status),
        "consumption": _consumption(s.consumption.data),
        "consumption_to_date": _to_date(s.consumption.data),
        "contract": _plain(s.contract.data),
        "last_bill": _last_bill(s.bill.data),
        "next_bill": _next_bill(s.bill.data),
        "blocks": {
            name: {"status": str(b.status), "updated_at": _iso(b.updated_at)}
            for name, b in s.blocks().items()
        },
    }
