"""Deadlines calendar (Shelf-Life, Tool Calibration, Work Orders) for ShopCrib."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import ShopCribConfigEntry
from .coordinator import ShopCribCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ShopCribConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the ShopCrib deadlines calendar."""
    async_add_entities([ShopCribDeadlinesCalendar(entry.runtime_data.coordinator)])


class ShopCribDeadlinesCalendar(
    CoordinatorEntity[ShopCribCoordinator], CalendarEntity
):
    """Calendar plotting consumable expirations, tool calibrations, and WO due dates."""

    _attr_has_entity_name = True
    _attr_name = "Deadlines"
    _attr_icon = "mdi:calendar-alert"

    def __init__(self, coordinator: ShopCribCoordinator) -> None:
        """Initialize the calendar entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_deadlines"
        self._attr_device_info = coordinator.device_info

    @property
    def event(self) -> CalendarEvent | None:
        """Return the next upcoming deadline (if any within warning window)."""
        upcoming: list[tuple[str, str]] = []
        for lot in self.coordinator.data.get("expiring_lots", []):
            upcoming.append(
                (lot["exp_date"][:10], f"Shelf-Life Exp: {lot['sku']} - {lot['name']}")
            )
        for tool in self.coordinator.data.get("calibrations_due", []):
            upcoming.append(
                (tool["cal_due_date"][:10], f"Tool Cal Due: {tool['name']}")
            )
        if not upcoming:
            return None

        upcoming.sort(key=lambda x: x[0])
        next_date_str, summary = upcoming[0]
        start_d = dt_util.parse_date(next_date_str)
        if not start_d:
            return None
        return CalendarEvent(
            start=start_d,
            end=start_d + timedelta(days=1),
            summary=summary,
        )

    async def async_get_events(
        self,
        hass: HomeAssistant,
        start_date: datetime,
        end_date: datetime,
    ) -> list[CalendarEvent]:
        """Query SQLite for all all-day deadline events in the requested window."""
        rows = await self.coordinator.db.async_get_calendar_deadlines(
            start_date.date().isoformat(), end_date.date().isoformat()
        )
        events: list[CalendarEvent] = []
        for row in rows:
            ev_date = dt_util.parse_date(row["date"])
            if ev_date:
                events.append(
                    CalendarEvent(
                        start=ev_date,
                        end=ev_date + timedelta(days=1),
                        summary=row["summary"],
                        description=row["description"],
                    )
                )
        return events
