"""Diagnostics with credentials and provider ids removed."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import BillPulseConfigEntry
from .contract import summary_attributes

TO_REDACT = {"username", "email", "password", "token", "refresh_token", "login_token", "gigya_cookies", "session_cookies", "pod", "pdr", "address", "number", "private_ref", "unique_id"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: BillPulseConfigEntry) -> dict[str, Any]:
    coordinator = entry.runtime_data
    supplies = []
    for snap in (coordinator.data or {}).values():
        attrs = summary_attributes(snap)  # already free of private data
        supplies.append(
            {
                "label": snap.supply.label,
                "utility": attrs["utility"],
                "status": attrs["supply_status"],
                "blocks": attrs["blocks"],
                "consumption": attrs["consumption"],
                "consumption_to_date": attrs["consumption_to_date"],
                "contract": attrs["contract"],
                "last_bill": attrs["last_bill"],
                "next_bill": attrs["next_bill"],
            }
        )
    return {
        "entry": async_redact_data(
            {"unique_id": entry.unique_id, "data": dict(entry.data), "options": dict(entry.options)},
            TO_REDACT,
        ),
        "last_update_success": coordinator.last_update_success,
        "supplies": async_redact_data(supplies, TO_REDACT),
    }
