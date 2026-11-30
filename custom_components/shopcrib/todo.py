"""Auto-managed Reorder To-Do list entity for ShopCrib."""

from __future__ import annotations

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ShopCribConfigEntry
from .coordinator import ShopCribCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ShopCribConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the ShopCrib reorder todo list."""
    async_add_entities([ShopCribReorderTodoEntity(entry.runtime_data.coordinator)])


class ShopCribReorderTodoEntity(
    CoordinatorEntity[ShopCribCoordinator], TodoListEntity
):
    """To-Do list surfacing all SKUs or specific MPNs below minimum stock."""

    _attr_has_entity_name = True
    _attr_name = "Reorder List"
    _attr_icon = "mdi:clipboard-list-outline"
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM

    def __init__(self, coordinator: ShopCribCoordinator) -> None:
        """Initialize the reorder list entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_reorder_list"
        self._attr_device_info = coordinator.device_info

    @property
    def todo_items(self) -> list[TodoItem]:
        """Build To-Do items dynamically from pooled and brand-specific low-stock query."""
        items: list[TodoItem] = []
        for row in self.coordinator.data.get("low_stock", []):
            shortage = max(
                float(row["reorder_qty"]),
                max(0.0, float(row["min_qty"]) - float(row["current_qty"])),
                1.0,
            )
            brand_alert = (
                f" [Brand Low: {row['mpn_shortages']}]"
                if row.get("mpn_shortages")
                else ""
            )
            supplier_str = ""
            if row.get("supplier"):
                pn = f" ({row['supplier_pn']})" if row.get("supplier_pn") else ""
                supplier_str = f" | Supplier: {row['supplier']}{pn}"
            mpn_str = (
                f" | Approved MPNs: {row['alt_mpns']}" if row.get("alt_mpns") else ""
            )

            items.append(
                TodoItem(
                    uid=row["id"],
                    summary=f"{row['sku']} — {row['name']} (Pooled: {row['current_qty']:g}, Order: {shortage:g} {row['uom']}){brand_alert}",
                    description=f"Pooled Min: {row['min_qty']:g} {row['uom']}{supplier_str}{mpn_str}",
                    status=(
                        TodoItemStatus.COMPLETED
                        if row["is_dismissed"]
                        else TodoItemStatus.NEEDS_ACTION
                    ),
                )
            )
        return items

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Allow marking a low-stock item as ordered/completed in HA UI."""
        if not item.uid:
            return
        dismissed = item.status == TodoItemStatus.COMPLETED
        await self.coordinator.db.async_set_reorder_dismissed(item.uid, dismissed)
        await self.coordinator.async_request_refresh()
