"""The ShopCrib integration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import config_validation as cv

from .const import (
    DOMAIN,
    PLATFORMS,
    SERVICE_ADJUST_STOCK,
    SERVICE_CHECKIN_TOOL,
    SERVICE_CHECKOUT_TOOL,
    SERVICE_CREATE_WORK_ORDER,
    SERVICE_DELETE_ITEM,
    SERVICE_UPSERT_ITEM,
    SERVICE_UPSERT_TOOL,
)
from .coordinator import ShopCribCoordinator
from .database import ShopCribDatabase


@dataclass
class ShopCribRuntimeData:
    """Runtime instances stored on ConfigEntry.runtime_data."""

    db: ShopCribDatabase
    coordinator: ShopCribCoordinator


ShopCribConfigEntry: TypeAlias = ConfigEntry[ShopCribRuntimeData]


def _resolve_target_runtime(
    hass: HomeAssistant, call: ServiceCall
) -> ShopCribRuntimeData:
    """Resolve target ShopCrib entry from optional entry_id or default to first loaded."""
    entries: list[ShopCribConfigEntry] = hass.config_entries.async_loaded_entries(
        DOMAIN
    )
    if not entries:
        raise HomeAssistantError("No active ShopCrib instances are loaded.")

    target_id = call.data.get("entry_id")
    if target_id:
        for entry in entries:
            if entry.entry_id == target_id:
                return entry.runtime_data
        raise HomeAssistantError(f"ShopCrib entry_id '{target_id}' was not found.")

    return entries[0].runtime_data


async def async_setup_entry(hass: HomeAssistant, entry: ShopCribConfigEntry) -> bool:
    """Set up ShopCrib from a config entry."""
    storage_dir = Path(hass.config.path(".storage"))
    db_path = storage_dir / f"{DOMAIN}_{entry.entry_id}.db"

    db = ShopCribDatabase(db_path)
    await db.async_initialize()

    coordinator = ShopCribCoordinator(hass, entry, db)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = ShopCribRuntimeData(db=db, coordinator=coordinator)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass)
    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: ShopCribConfigEntry
) -> None:
    """Refresh coordinator when options change."""
    await entry.runtime_data.coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: ShopCribConfigEntry) -> bool:
    """Unload a config entry and close SQLite cleanly."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.db.async_close()

        if not hass.config_entries.async_loaded_entries(DOMAIN):
            for svc in (
                SERVICE_UPSERT_ITEM,
                SERVICE_ADJUST_STOCK,
                SERVICE_DELETE_ITEM,
                SERVICE_UPSERT_TOOL,
                SERVICE_CHECKOUT_TOOL,
                SERVICE_CHECKIN_TOOL,
                SERVICE_CREATE_WORK_ORDER,
            ):
                hass.services.async_remove(DOMAIN, svc)

    return unload_ok


def _async_register_services(hass: HomeAssistant) -> None:
    """Register ShopCrib domain actions once."""
    if hass.services.has_service(DOMAIN, SERVICE_ADJUST_STOCK):
        return

    async def handle_upsert_item(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await rt.db.async_upsert_item(
            sku=call.data["sku"],
            name=call.data["name"],
            category=call.data.get("category", "general"),
            uom=call.data.get("uom", "ea"),
            min_qty=call.data.get("min_qty", 0.0),
            reorder_qty=call.data.get("reorder_qty", 0.0),
            unit_cost=call.data.get("unit_cost", 0.0),
            unit_price=call.data.get("unit_price", 0.0),
            barcode=call.data.get("barcode"),
            supplier=call.data.get("supplier"),
            supplier_pn=call.data.get("supplier_pn"),
            notes=call.data.get("notes"),
        )
        await rt.coordinator.async_request_refresh()

    async def handle_adjust_stock(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        try:
            await rt.db.async_adjust_stock(
                sku=call.
