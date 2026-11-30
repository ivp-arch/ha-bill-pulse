"""Constants for Bill Pulse."""

from homeassistant.const import Platform

DOMAIN = "bill_pulse"
PLATFORMS: list[Platform] = [Platform.SENSOR]

CONF_PROVIDER = "provider"
# Supplies the user chose to hide. Exclusions (not inclusions) so a supply
# added to the account later shows up by default.
CONF_EXCLUDED = "excluded_supplies"
# Plenitude only: electricity energy price in EUR/kWh entered by the user
# (the customer area does not show it), used for the energy cost statistics.
CONF_ENERGY_PRICE = "energy_price"

CARD_FILENAME = "bill-pulse-card.js"
CARD_URL_PATH = f"/{DOMAIN}/{CARD_FILENAME}"
