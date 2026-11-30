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


def test_recorder_statistics_apis_exist():
    from typing import get_type_hints

    from homeassistant.components.recorder.models import (
        StatisticData,
        StatisticMeanType,
        StatisticMetaData,
    )
    from homeassistant.components.recorder.statistics import (  # noqa: F401
        async_add_external_statistics,
        get_last_statistics,
        valid_statistic_id,
    )
    from homeassistant.const import UnitOfEnergy, UnitOfVolume
    from homeassistant.util.unit_conversion import EnergyConverter, VolumeConverter

    assert set(get_type_hints(StatisticMetaData)) >= {
        "mean_type", "has_sum", "name", "source", "statistic_id",
        "unit_class", "unit_of_measurement",
    }
    assert set(get_type_hints(StatisticData)) >= {"start", "state", "sum"}
    assert StatisticMeanType.NONE == 0
    assert EnergyConverter.UNIT_CLASS == "energy"
    assert VolumeConverter.UNIT_CLASS == "volume"
    assert UnitOfEnergy.KILO_WATT_HOUR == "kWh" in EnergyConverter.VALID_UNITS
    assert UnitOfVolume.CUBIC_METERS == "m³" in VolumeConverter.VALID_UNITS
    assert valid_statistic_id("bill_pulse:gas_123_4_cost")
    assert not valid_statistic_id("bill_pulse:gas-123_cost")
    assert not valid_statistic_id("bill_pulse:gas__1_cost")


def test_statistics_import_apis_exist():
    import inspect

    from homeassistant.components.recorder import get_instance  # noqa: F401
    from homeassistant.components.recorder.statistics import statistics_during_period
    from homeassistant.config_entries import ConfigEntry, OptionsFlow
    from homeassistant.helpers.selector import NumberSelectorConfig, NumberSelectorMode
    from homeassistant.helpers.storage import Store

    assert list(inspect.signature(statistics_during_period).parameters)[:7] == [
        "hass", "start_time", "end_time", "statistic_ids", "period", "units", "types",
    ]
    assert hasattr(ConfigEntry, "async_create_background_task")
    assert hasattr(OptionsFlow, "add_suggested_values_to_schema")
    assert {"min", "step", "mode"} <= set(NumberSelectorConfig.__annotations__)
    assert NumberSelectorMode.BOX == "box"
    assert hasattr(Store, "async_remove")
