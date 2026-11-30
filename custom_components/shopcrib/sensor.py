"""Summary and operational alert sensors for ShopCrib."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ShopCribConfigEntry
from .coordinator import ShopCribCoordinator


@dataclass(frozen=True, kw_only=True)
class ShopCribSensorDescription(SensorEntityDescription):
    """Describe a ShopCrib summary sensor."""

    value_fn: Callable[[dict[str, Any]], int | float]
    attr_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


SENSORS: tuple[ShopCribSensorDescription, ...] = (
    ShopCribSensorDescription(
        key="total_skus",
        name="Total SKUs",
        icon="mdi:package-variant-closed",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d["total_skus"],
        attr_fn=lambda d: {
            "mpn_count": len(d.get("mpn_xrefs", [])),
            "mpn_xrefs": d.get("mpn_xrefs", [])[:40],
            "shop_users": d.get("shop_users", [])[:30],
        },
    ),
    ShopCribSensorDescription(
        key="low_stock_items",
        name="Low Stock Items",
        icon="mdi:cart-arrow-down",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d["low_stock"]),
        attr_fn=lambda d: {"items": d["low_stock"][:25]},
    ),
    ShopCribSensorDescription(
        key="serialized_stock",
        name="Serialized Stock",
        icon="mdi:barcode-scan",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d.get("serialized_in_stock", [])),
        attr_fn=lambda d: {
            "in_stock": d.get("serialized_in_stock", [])[:25],
            "installed": d.get("serialized_installed", [])[:25],
        },
    ),
    ShopCribSensorDescription(
        key="quarantine_cores",
        name="Quarantine & Cores",
        icon="mdi:tag-off-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d.get("quarantine_parts", [])),
        attr_fn=lambda d: {"parts": d.get("quarantine_parts", [])[:25]},
    ),
    ShopCribSensorDescription(
        key="expiring_lots",
        name="Expiring Lots",
        icon="mdi:clock-alert-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d["expiring_lots"]),
        attr_fn=lambda d: {"lots": d["expiring_lots"][:25]},
    ),
    ShopCribSensorDescription(
        key="total_tools",
        name="Total Tools",
        icon="mdi:tools",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d.get("total_tools", 0),
        attr_fn=lambda d: {
            "roster": d.get("tool_roster", [])[:30],
            "loaned_tools": d.get("loaned_tools", [])[:20],
            "displaced_tools": d.get("displaced_tools", [])[:20],
        },
    ),
    ShopCribSensorDescription(
        key="checked_out_tools",
        name="Checked Out Tools",
        icon="mdi:toolbox-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d["checked_out_tools"]),
        attr_fn=lambda d: {"tools": d["checked_out_tools"][:25]},
    ),
    ShopCribSensorDescription(
        key="unavailable_tools",
        name="Unavailable Tools",
        icon="mdi:wrench-cog-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d.get("unavailable_tools", [])),
        attr_fn=lambda d: {"tools": d.get("unavailable_tools", [])[:25]},
    ),
    ShopCribSensorDescription(
        key="calibrations_due",
        name="Calibrations Due",
        icon="mdi:wrench-clock",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d["calibrations_due"]),
        attr_fn=lambda d: {"tools": d["calibrations_due"][:25]},
    ),
    ShopCribSensorDescription(
        key="active_work_orders",
        name="Active Work Orders",
        icon="mdi:clipboard-text-clock-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: len(d["active_work_orders"]),
        attr_fn=lambda d: {
            "work_orders": d["active_work_orders"][:25],
            "next_wo_preview": d.get("next_wo_preview"),
            "wo_pattern": d.get("wo_pattern"),
            "wo_reset_period": d.get("wo_reset_period"),
            "wo_next_seq": d.get("wo_next_seq"),
        },
    ),
    ShopCribSensorDescription(
        key="unpaid_invoices",
        name="Unpaid Invoices",
        icon="mdi:file-document-alert-outline",
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda d: d["unpaid_invoice_count"],
        attr_fn=lambda d: {"outstanding_balance": d["unpaid_invoice_balance"]},
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ShopCribConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up ShopCrib summary sensors."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities(ShopCribSensor(coordinator, desc) for desc in SENSORS)


class ShopCribSensor(CoordinatorEntity[ShopCribCoordinator], SensorEntity):
    """Representation of a ShopCrib operational metric."""

    _attr_has_entity_name = True
    entity_description: ShopCribSensorDescription

    def __init__(
        self,
        coordinator: ShopCribCoordinator,
        description: ShopCribSensorDescription,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{description.key}"
        self._attr_device_info = coordinator.device_info

    @property
    def native_value(self) -> int | float:
        """Return the current sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return bounded summary attributes."""
        if self.entity_description.attr_fn:
            return self.entity_description.attr_fn(self.coordinator.data)
        return None
