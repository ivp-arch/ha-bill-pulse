"""Entity registry helpers shared by the sensor tests."""

from homeassistant.helpers import entity_registry as er

from custom_components.bill_pulse.const import DOMAIN


def unique_ids(hass, entry):
    return sorted(e.unique_id for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id))


def entity_id(hass, unique_id):
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique_id)
