"""Guard: the Home Assistant APIs this integration relies on exist."""


def test_ha_apis_exist():
    from homeassistant.components.diagnostics import async_redact_data  # noqa: F401
    from homeassistant.config_entries import ConfigFlow, OptionsFlow  # noqa: F401
    from homeassistant.exceptions import ConfigEntryAuthFailed  # noqa: F401
    from homeassistant.helpers.update_coordinator import (  # noqa: F401
        DataUpdateCoordinator,
        UpdateFailed,
    )

    assert hasattr(ConfigFlow, "_get_reauth_entry")
    assert hasattr(ConfigFlow, "async_update_reload_and_abort")
