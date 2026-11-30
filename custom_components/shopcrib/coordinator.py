"""Event-driven DataUpdateCoordinator for ShopCrib."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_CAL_WARN_DAYS,
    CONF_CRIB_NAME,
    CONF_EXPIRY_WARN_DAYS,
    DEFAULT_CAL_WARN_DAYS,
    DEFAULT_EXPIRY_WARN_DAYS,
    DOMAIN,
)
from .database import ShopCribDatabase

_LOGGER = logging.getLogger(__name__)


class ShopCribCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator pushing SQLite summary state to HA entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        db: ShopCribDatabase,
    ) -> None:
        """Initialize the ShopCrib coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_{entry.entry_id}",
            # Periodic refresh catches midnight date rollovers for expirations/calibrations
            update_interval=timedelta(minutes=15),
        )
        self.entry = entry
        self.db = db
        self.crib_name: str = entry.data[CONF_CRIB_NAME]

    @property
    def device_info(self) -> DeviceInfo:
        """Return virtual device grouping all entities for this ShopCrib."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.entry.entry_id)},
            name=self.crib_name,
            manufacturer="ShopCrib",
            model="Local Parts, Tool & Work Order Crib",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch rolled-up counts and alert lists from SQLite."""
        exp_days = int(
            self.entry.options.get(CONF_EXPIRY_WARN_DAYS, DEFAULT_EXPIRY_WARN_DAYS)
        )
        cal_days = int(
            self.entry.options.get(CONF_CAL_WARN_DAYS, DEFAULT_CAL_WARN_DAYS)
        )
        return await self.db.async_get_summary(
            expiry_warn_days=exp_days, cal_warn_days=cal_days
        )
