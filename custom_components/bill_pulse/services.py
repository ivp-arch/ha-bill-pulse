"""Services: rewrite the energy statistics from a day on."""

from __future__ import annotations

from datetime import date
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.util import dt as dt_util

from .const import DOMAIN

SERVICE_REIMPORT = "reimport_statistics"
ATTR_CONFIG_ENTRY_ID = "config_entry_id"
ATTR_START_DATE = "start_date"

_SCHEMA = vol.Schema({vol.Required(ATTR_CONFIG_ENTRY_ID): cv.string, vol.Required(ATTR_START_DATE): cv.date})


def _invalid(key: str) -> ServiceValidationError:
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


async def _async_reimport(call: ServiceCall) -> ServiceResponse:
    hass = call.hass
    entry = hass.config_entries.async_get_entry(call.data[ATTR_CONFIG_ENTRY_ID])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise _invalid("entry_not_loaded")
    start_date: date = call.data[ATTR_START_DATE]
    if start_date > dt_util.now().date():
        raise _invalid("start_in_future")
    coordinator = entry.runtime_data
    if coordinator.statistics is None:
        raise _invalid("entry_not_loaded")
    results: dict[str, Any] = await coordinator.statistics.async_reimport(
        coordinator, dt_util.start_of_local_day(start_date)
    )
    return results


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    hass.services.async_register(
        DOMAIN, SERVICE_REIMPORT, _async_reimport, schema=_SCHEMA, supports_response=SupportsResponse.OPTIONAL
    )
