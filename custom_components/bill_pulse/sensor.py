"""Sensors: one summary per supply plus value sensors for the fields provided."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import BillPulseConfigEntry
from .const import DOMAIN
from .contract import summary_attributes, summary_state
from .coordinator import BillPulseCoordinator
from .models import BlockStatus, SupplySnapshot, Utility

SUMMARY_STATES = ["ok", "partial", "unavailable", "auth_required", "closed"]
# Used when no consumption has been read yet.
_DEFAULT_UNIT = {Utility.ELECTRICITY: "kWh", Utility.GAS: "m³"}


def _unit(snap: SupplySnapshot) -> str | None:
    data = snap.consumption.data
    # Only called for energy supplies (internet has no consumption sensors); the
    # default keeps their unit known before any reading.
    return data.unit if data is not None else _DEFAULT_UNIT.get(snap.supply.utility)


def _price_unit(snap: SupplySnapshot) -> str | None:
    # The contract may price a different unit than the meter reads (Smc vs m³).
    contract = snap.contract.data
    unit = contract.unit if contract is not None and contract.unit else _unit(snap)
    return f"€/{unit}" if unit else None


@dataclass(frozen=True, kw_only=True)
class ValueDescription(SensorEntityDescription):
    """A value read from one block of a snapshot."""

    block: str
    value_fn: Callable[[Any], float | None]
    unit_fn: Callable[[SupplySnapshot], str | None]
    # Utilities that get this sensor; None means all of them.
    utilities: frozenset[Utility] | None = None


_ENERGY = frozenset({Utility.ELECTRICITY, Utility.GAS})

VALUE_SENSORS: tuple[ValueDescription, ...] = (
    ValueDescription(
        key="last_consumption",
        translation_key="last_consumption",
        block="consumption",
        value_fn=lambda d: d.value,
        unit_fn=_unit,
        utilities=_ENERGY,
    ),
    ValueDescription(
        key="unit_price",
        translation_key="unit_price",
        block="contract",
        value_fn=lambda d: d.unit_price,
        unit_fn=_price_unit,
        utilities=_ENERGY,
    ),
    ValueDescription(
        key="monthly_fee",
        translation_key="monthly_fee",
        device_class=SensorDeviceClass.MONETARY,
        block="contract",
        value_fn=lambda d: d.fixed_fee_monthly,
        unit_fn=lambda s: "€",
        utilities=frozenset({Utility.INTERNET}),
    ),
    ValueDescription(
        key="monthly_installment",
        translation_key="monthly_installment",
        device_class=SensorDeviceClass.MONETARY,
        block="contract",
        value_fn=lambda d: d.monthly_installment,
        unit_fn=lambda s: "€",
        utilities=_ENERGY,
    ),
    ValueDescription(
        key="last_bill_amount",
        translation_key="last_bill_amount",
        device_class=SensorDeviceClass.MONETARY,
        block="bill",
        value_fn=lambda d: d.amount,
        unit_fn=lambda s: "€",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BillPulseConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create entities for the supplies known at setup."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for key, snap in (coordinator.data or {}).items():
        entities.append(SummarySensor(coordinator, key))
        for description in VALUE_SENSORS:
            if description.utilities is not None and snap.supply.utility not in description.utilities:
                continue
            block = snap.blocks()[description.block]
            # A failed block may recover later: create its sensors now (unknown
            # until data arrive). A block that answered without the field: skip.
            provided = block.data is not None and description.value_fn(block.data) is not None
            if block.status is BlockStatus.ERROR or provided:
                entities.append(ValueSensor(coordinator, key, description))
    async_add_entities(entities)


class _SupplyEntity(CoordinatorEntity[BillPulseCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: BillPulseCoordinator, supply_key: str, suffix: str) -> None:
        super().__init__(coordinator)
        self._key = supply_key
        base = f"{coordinator.config_entry.unique_id}_{supply_key}"
        self._attr_unique_id = f"{base}_{suffix}"
        supply = coordinator.data[supply_key].supply
        # Device name comes from the "device" translations (Italian UI).
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, base)},
            translation_key=str(supply.utility),
            translation_placeholders={
                "provider": coordinator.provider.NAME,
                "index": f" {supply.index}" if supply.index > 1 else "",
            },
            manufacturer=coordinator.provider.NAME,
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def snapshot(self) -> SupplySnapshot | None:
        return (self.coordinator.data or {}).get(self._key)


class SummarySensor(_SupplyEntity):
    """State and full attribute contract for one supply."""

    _attr_translation_key = "summary"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = SUMMARY_STATES

    def __init__(self, coordinator: BillPulseCoordinator, supply_key: str) -> None:
        super().__init__(coordinator, supply_key, "summary")

    @property
    def available(self) -> bool:
        # Stays available when credentials are rejected, to show auth_required
        # with the last known data.
        return self.snapshot is not None

    @property
    def native_value(self) -> str | None:
        snap = self.snapshot
        if snap is None:
            return None
        if not self.coordinator.last_update_success:
            if isinstance(self.coordinator.last_exception, ConfigEntryAuthFailed):
                return "auth_required"
            return "unavailable"
        return summary_state(snap)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        snap = self.snapshot
        return summary_attributes(snap) if snap else None


class ValueSensor(_SupplyEntity):
    """One numeric field of one block."""

    entity_description: ValueDescription

    def __init__(self, coordinator: BillPulseCoordinator, supply_key: str, description: ValueDescription) -> None:
        super().__init__(coordinator, supply_key, description.key)
        self.entity_description = description
        self._attr_native_unit_of_measurement = description.unit_fn(coordinator.data[supply_key])

    @property
    def native_value(self) -> float | None:
        snap = self.snapshot
        if snap is None:
            return None
        data = snap.blocks()[self.entity_description.block].data
        return self.entity_description.value_fn(data) if data is not None else None
