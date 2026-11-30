"""Diagnostics support for ShopCrib (redacting SMTP credentials)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import ShopCribConfigEntry
from .const import CONF_SMTP_PASSWORD, CONF_SMTP_USER

TO_REDACT = {CONF_SMTP_PASSWORD, CONF_SMTP_USER}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ShopCribConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    return {
        "entry_data": dict(entry.data),
        "options": async_redact_data(dict(entry.options), TO_REDACT),
        "summary_counts": {
            "total_skus": entry.runtime_data.coordinator.data.get("total_skus"),
            "low_stock_count": len(
                entry.runtime_data.coordinator.data.get("low_stock", [])
            ),
            "checked_out_tools_count": len(
                entry.runtime_data.coordinator.data.get("checked_out_tools", [])
            ),
            "active_work_orders_count": len(
                entry.runtime_data.coordinator.data.get("active_work_orders", [])
            ),
        },
    }
