"""The ShopCrib integration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized
from homeassistant.helpers import (
    category_registry as cr,
    config_validation as cv,
    entity_registry as er,
)

from .const import (
    CONF_WO_PATTERN,
    CONF_WO_RESET_PERIOD,
    DEFAULT_WO_PATTERN,
    DEFAULT_WO_RESET_PERIOD,
    DOMAIN,
    PLATFORMS,
    SERVICE_ADJUST_STOCK,
    SERVICE_CHECKIN_TOOL,
    SERVICE_CHECKOUT_TOOL,
    SERVICE_CONFIGURE_WO_NUMBERING,
    SERVICE_CREATE_WORK_ORDER,
    SERVICE_DELETE_ITEM,
    SERVICE_DELETE_ITEM_MPN,
    SERVICE_DELETE_SERIALIZED_PART,
    SERVICE_DELETE_TOOL,
    SERVICE_DELETE_USER,
    SERVICE_MERGE_ITEMS,
    SERVICE_SET_SERIALIZED_PART_STATUS,
    SERVICE_SET_TOOL_STATUS,
    SERVICE_SET_WORK_ORDER_STATUS,
    SERVICE_UNMERGE_MPN,
    SERVICE_UPSERT_ITEM,
    SERVICE_UPSERT_ITEM_MPN,
    SERVICE_UPSERT_SERIALIZED_PART,
    SERVICE_UPSERT_TOOL,
    SERVICE_UPSERT_USER,
    VALID_PART_CONDITIONS,
    VALID_PART_STATUSES,
    VALID_TOOL_STATUSES,
    VALID_USER_ROLES,
    VALID_WO_RESET_PERIODS,
    VALID_WO_STATUSES,
)
from .coordinator import ShopCribCoordinator
from .database import ShopCribDatabase

HELPER_DOMAINS = {
    "input_boolean",
    "input_text",
    "input_number",
    "input_select",
    "input_datetime",
    "input_button",
    "counter",
    "timer",
    "schedule",
}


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


async def _async_resolve_actor_name(
    hass: HomeAssistant, call: ServiceCall
) -> str | None:
    """Return explicit user_name from payload, or auto-resolve the logged-in HA user's name."""
    explicit = call.data.get("user_name")
    if explicit and str(explicit).strip():
        return str(explicit).strip()
    if call.context.user_id:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user and user.name:
            return user.name
    return None


async def _async_require_admin(
    hass: HomeAssistant, rt: ShopCribRuntimeData, call: ServiceCall
) -> None:
    """Verify HA Admin account OR valid ShopCrib Admin PIN (for shared shop kiosks)."""
    if call.context.user_id:
        user = await hass.auth.async_get_user(call.context.user_id)
        if user is not None and not user.is_admin:
            actor = call.data.get("user_name") or user.name
            admin_pin = call.data.get("admin_pin")
            if await rt.db.async_verify_admin_pin(actor, admin_pin):
                return
            raise Unauthorized(context=call.context, permission="admin")


async def async_setup_entry(hass: HomeAssistant, entry: ShopCribConfigEntry) -> bool:
    """Set up ShopCrib from a config entry."""
    storage_dir = Path(hass.config.path(".storage"))
    db_path = storage_dir / f"{DOMAIN}_{entry.entry_id}.db"

    db = ShopCribDatabase(db_path)
    await db.async_initialize(
        default_wo_pattern=entry.options.get(CONF_WO_PATTERN, DEFAULT_WO_PATTERN),
        default_wo_reset=entry.options.get(
            CONF_WO_RESET_PERIOD, DEFAULT_WO_RESET_PERIOD
        ),
    )

    coordinator = ShopCribCoordinator(hass, entry, db)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = ShopCribRuntimeData(db=db, coordinator=coordinator)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _async_register_services(hass)

    # Categorize existing ungrouped shopcrib helpers now, and watch for new ones
    async_ensure_shopcrib_helper_category(hass)
    entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            lambda event: _async_on_entity_created(hass, event),
        )
    )

    return True


async def _async_update_listener(
    hass: HomeAssistant, entry: ShopCribConfigEntry
) -> None:
    """Sync WO numbering options and refresh coordinator when options change."""
    if CONF_WO_PATTERN in entry.options or CONF_WO_RESET_PERIOD in entry.options:
        await entry.runtime_data.db.async_configure_wo_numbering(
            pattern=entry.options.get(CONF_WO_PATTERN),
            reset_period=entry.options.get(CONF_WO_RESET_PERIOD),
        )
    await entry.runtime_data.coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: ShopCribConfigEntry) -> bool:
    """Unload a config entry and close SQLite cleanly."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        await entry.runtime_data.db.async_close()

        if not hass.config_entries.async_loaded_entries(DOMAIN):
            for svc in (
                SERVICE_UPSERT_USER,
                SERVICE_DELETE_USER,
                SERVICE_UPSERT_ITEM,
                SERVICE_ADJUST_STOCK,
                SERVICE_DELETE_ITEM,
                SERVICE_UPSERT_ITEM_MPN,
                SERVICE_DELETE_ITEM_MPN,
                SERVICE_MERGE_ITEMS,
                SERVICE_UNMERGE_MPN,
                SERVICE_UPSERT_SERIALIZED_PART,
                SERVICE_SET_SERIALIZED_PART_STATUS,
                SERVICE_DELETE_SERIALIZED_PART,
                SERVICE_UPSERT_TOOL,
                SERVICE_CHECKOUT_TOOL,
                SERVICE_CHECKIN_TOOL,
                SERVICE_SET_TOOL_STATUS,
                SERVICE_DELETE_TOOL,
                SERVICE_CREATE_WORK_ORDER,
                SERVICE_SET_WORK_ORDER_STATUS,
                SERVICE_CONFIGURE_WO_NUMBERING,
            ):
                hass.services.async_remove(DOMAIN, svc)

    return unload_ok


def _async_register_services(hass: HomeAssistant) -> None:
    """Register ShopCrib domain actions once."""
    if hass.services.has_service(DOMAIN, SERVICE_ADJUST_STOCK):
        return

    async def handle_upsert_user(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        try:
            await rt.db.async_upsert_shop_user(
                username=call.data["username"],
                display_name=call.data["display_name"],
                role=call.data.get("role", "tech"),
                pin=call.data.get("pin"),
                badge_uid=call.data.get("badge_uid"),
                cert_ref=call.data.get("cert_ref"),
                active=call.data.get("active", True),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_delete_user(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        try:
            await rt.db.async_delete_shop_user(username=call.data["username"])
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_upsert_item(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await rt.db.async_upsert_item(
            sku=call.data["sku"],
            name=call.data["name"],
            category=call.data.get("category", "general"),
            uom=call.data.get("uom", "ea"),
            is_serialized=call.data.get("is_serialized"),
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
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_adjust_stock(
                sku=call.data["sku"],
                delta_qty=call.data["delta_qty"],
                mpn=call.data.get("mpn"),
                manufacturer=call.data.get("manufacturer"),
                lot_number=call.data.get("lot_number"),
                exp_date=call.data.get("exp_date"),
                cert_ref=call.data.get("cert_ref"),
                location_code=call.data.get("location_code"),
                wo_number=call.data.get("wo_number"),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_delete_item(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_delete_item(
                sku=call.data["sku"],
                force_purge=call.data.get("force_purge", False),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_upsert_item_mpn(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        try:
            await rt.db.async_upsert_item_mpn(
                sku=call.data["sku"],
                mpn=call.data["mpn"],
                manufacturer=call.data.get("manufacturer", ""),
                min_qty=call.data.get("min_qty"),
                supplier=call.data.get("supplier"),
                supplier_pn=call.data.get("supplier_pn"),
                barcode=call.data.get("barcode"),
                is_primary=call.data.get("is_primary", False),
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_delete_item_mpn(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        try:
            await rt.db.async_delete_item_mpn(
                sku=call.data["sku"],
                mpn=call.data["mpn"],
                manufacturer=call.data.get("manufacturer"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_merge_items(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_merge_items(
                source_sku=call.data["source_sku"],
                target_sku=call.data["target_sku"],
                source_manufacturer=call.data.get("source_manufacturer", ""),
                keep_source_min_as_mpn_min=call.data.get(
                    "keep_source_min_as_mpn_min", False
                ),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_unmerge_mpn(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_unmerge_mpn(
                parent_sku=call.data["parent_sku"],
                mpn=call.data["mpn"],
                new_sku=call.data.get("new_sku"),
                new_name=call.data.get("new_name"),
                min_qty=call.data.get("min_qty"),
                reorder_qty=call.data.get("reorder_qty", 0.0),
                move_matching_stock=call.data.get("move_matching_stock", True),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_upsert_serialized_part(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_upsert_serialized_part(
                sku=call.data["sku"],
                serial_num=call.data["serial_num"],
                mpn=call.data.get("mpn"),
                manufacturer=call.data.get("manufacturer"),
                condition=call.data.get("condition", "new"),
                status=call.data.get("status", "in_stock"),
                location_code=call.data.get("location_code"),
                cert_ref=call.data.get("cert_ref"),
                mfg_date=call.data.get("mfg_date"),
                exp_date=call.data.get("exp_date"),
                tsn=call.data.get("tsn"),
                tso=call.data.get("tso"),
                unit_cost=call.data.get("unit_cost", 0.0),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_set_serialized_part_status(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        if call.data["status"] == "scrapped":
            await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_set_serialized_part_status(
                sku=call.data["sku"],
                serial_num=call.data["serial_num"],
                status=call.data["status"],
                condition=call.data.get("condition"),
                location_code=call.data.get("location_code"),
                asset_identifier=call.data.get("asset_identifier"),
                wo_number=call.data.get("wo_number"),
                cert_ref=call.data.get("cert_ref"),
                exp_date=call.data.get("exp_date"),
                tsn=call.data.get("tsn"),
                tso=call.data.get("tso"),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_delete_serialized_part(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_delete_serialized_part(
                sku=call.data["sku"],
                serial_num=call.data["serial_num"],
                force_purge=call.data.get("force_purge", False),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_upsert_tool(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        try:
            await rt.db.async_upsert_tool(
                tool_num=call.data["tool_num"],
                name=call.data["name"],
                is_kit=call.data.get("is_kit", False),
                parent_tool_num=call.data.get("parent_tool_num"),
                manufacturer=call.data.get("manufacturer"),
                mpn=call.data.get("mpn"),
                serial_num=call.data.get("serial_num"),
                consumable_sku=call.data.get("consumable_sku"),
                home_location_code=call.data.get("home_location_code"),
                current_location_code=call.data.get("current_location_code"),
                owner=call.data.get("owner"),
                home_base=call.data.get("home_base"),
                cal_due_date=call.data.get("cal_due_date"),
                cal_interval_days=call.data.get("cal_interval_days"),
                barcode=call.data.get("barcode"),
                cert_ref=call.data.get("cert_ref"),
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_checkout_tool(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_set_tool_checkout(
                tool_num=call.data["tool_num"],
                checked_out=True,
                user_name=actor,
                target=call.data.get("target"),
                wo_number=call.data.get("wo_number"),
                current_location_code=call.data.get("current_location_code"),
                cascade_subtools=call.data.get("cascade_subtools", True),
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_checkin_tool(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_set_tool_checkout(
                tool_num=call.data["tool_num"],
                checked_out=False,
                user_name=actor,
                current_location_code=call.data.get("current_location_code"),
                return_to_home_location=call.data.get("return_to_home_location", True),
                cascade_subtools=call.data.get("cascade_subtools", True),
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_set_tool_status(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        if call.data["status"] == "retired":
            await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_set_tool_status(
                tool_num=call.data["tool_num"],
                status=call.data["status"],
                current_location_code=call.data.get("current_location_code"),
                cal_due_date=call.data.get("cal_due_date"),
                reset_cal_from_today=call.data.get("reset_cal_from_today", False),
                cert_ref=call.data.get("cert_ref"),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_delete_tool(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_delete_tool(
                tool_num=call.data["tool_num"],
                force_purge=call.data.get("force_purge", False),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_create_wo(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_create_work_order(
                wo_number=call.data.get("wo_number"),
                title=call.data["title"],
                asset_identifier=call.data.get("asset_identifier"),
                client_name=call.data.get("client_name"),
                due_date=call.data.get("due_date"),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except Exception as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_set_wo_status(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_set_work_order_status(
                wo_number=call.data["wo_number"],
                status=call.data["status"],
                meter_out=call.data.get("meter_out"),
                user_name=actor,
                notes=call.data.get("notes"),
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    async def handle_configure_wo_numbering(call: ServiceCall) -> None:
        rt = _resolve_target_runtime(hass, call)
        await _async_require_admin(hass, rt, call)
        actor = await _async_resolve_actor_name(hass, call)
        try:
            await rt.db.async_configure_wo_numbering(
                pattern=call.data.get("pattern"),
                reset_period=call.data.get("reset_period"),
                next_seq=call.data.get("next_seq"),
                user_name=actor,
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        await rt.coordinator.async_request_refresh()

    hass.services.async_register(
        DOMAIN,
        SERVICE_UPSERT_USER,
        handle_upsert_user,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("username"): cv.string,
                vol.Required("display_name"): cv.string,
                vol.Optional("role", default="tech"): vol.In(VALID_USER_ROLES),
                vol.Optional("pin"): cv.string,
                vol.Optional("badge_uid"): cv.string,
                vol.Optional("cert_ref"): cv.string,
                vol.Optional("active", default=True): cv.boolean,
                vol.Optional("admin_pin"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_USER,
        handle_delete_user,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("username"): cv.string,
                vol.Optional("admin_pin"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_UPSERT_ITEM,
        handle_upsert_item,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("name"): cv.string,
                vol.Optional("category", default="general"): cv.string,
                vol.Optional("uom", default="ea"): cv.string,
                vol.Optional("is_serialized"): cv.boolean,
                vol.Optional("min_qty", default=0): vol.Coerce(float),
                vol.Optional("reorder_qty", default=0): vol.Coerce(float),
                vol.Optional("unit_cost", default=0): vol.Coerce(float),
                vol.Optional("unit_price", default=0): vol.Coerce(float),
                vol.Optional("barcode"): cv.string,
                vol.Optional("supplier"): cv.string,
                vol.Optional("supplier_pn"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_ADJUST_STOCK,
        handle_adjust_stock,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("delta_qty"): vol.Coerce(float),
                vol.Optional("mpn"): cv.string,
                vol.Optional("manufacturer"): cv.string,
                vol.Optional("lot_number"): cv.string,
                vol.Optional("exp_date"): cv.string,
                vol.Optional("cert_ref"): cv.string,
                vol.Optional("location_code"): cv.string,
                vol.Optional("wo_number"): cv.string,
                vol.Optional("user_name"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_ITEM,
        handle_delete_item,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Optional("force_purge", default=False): cv.boolean,
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_UPSERT_ITEM_MPN,
        handle_upsert_item_mpn,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("mpn"): cv.string,
                vol.Optional("manufacturer", default=""): cv.string,
                vol.Optional("min_qty"): vol.Coerce(float),
                vol.Optional("supplier"): cv.string,
                vol.Optional("supplier_pn"): cv.string,
                vol.Optional("barcode"): cv.string,
                vol.Optional("is_primary", default=False): cv.boolean,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_ITEM_MPN,
        handle_delete_item_mpn,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("mpn"): cv.string,
                vol.Optional("manufacturer"): cv.string,
                vol.Optional("admin_pin"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_MERGE_ITEMS,
        handle_merge_items,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("source_sku"): cv.string,
                vol.Required("target_sku"): cv.string,
                vol.Optional("source_manufacturer", default=""): cv.string,
                vol.Optional("keep_source_min_as_mpn_min", default=False): cv.boolean,
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_UNMERGE_MPN,
        handle_unmerge_mpn,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("parent_sku"): cv.string,
                vol.Required("mpn"): cv.string,
                vol.Optional("new_sku"): cv.string,
                vol.Optional("new_name"): cv.string,
                vol.Optional("min_qty"): vol.Coerce(float),
                vol.Optional("reorder_qty", default=0): vol.Coerce(float),
                vol.Optional("move_matching_stock", default=True): cv.boolean,
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_UPSERT_SERIALIZED_PART,
        handle_upsert_serialized_part,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("serial_num"): cv.string,
                vol.Optional("mpn"): cv.string,
                vol.Optional("manufacturer"): cv.string,
                vol.Optional("condition", default="new"): vol.In(VALID_PART_CONDITIONS),
                vol.Optional("status", default="in_stock"): vol.In(VALID_PART_STATUSES),
                vol.Optional("location_code"): cv.string,
                vol.Optional("cert_ref"): cv.string,
                vol.Optional("mfg_date"): cv.string,
                vol.Optional("exp_date"): cv.string,
                vol.Optional("tsn"): vol.Coerce(float),
                vol.Optional("tso"): vol.Coerce(float),
                vol.Optional("unit_cost", default=0): vol.Coerce(float),
                vol.Optional("user_name"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_SERIALIZED_PART_STATUS,
        handle_set_serialized_part_status,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("serial_num"): cv.string,
                vol.Required("status"): vol.In(VALID_PART_STATUSES),
                vol.Optional("condition"): vol.In(VALID_PART_CONDITIONS),
                vol.Optional("location_code"): cv.string,
                vol.Optional("asset_identifier"): cv.string,
                vol.Optional("wo_number"): cv.string,
                vol.Optional("cert_ref"): cv.string,
                vol.Optional("exp_date"): cv.string,
                vol.Optional("tsn"): vol.Coerce(float),
                vol.Optional("tso"): vol.Coerce(float),
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_SERIALIZED_PART,
        handle_delete_serialized_part,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("sku"): cv.string,
                vol.Required("serial_num"): cv.string,
                vol.Optional("force_purge", default=False): cv.boolean,
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_UPSERT_TOOL,
        handle_upsert_tool,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("tool_num"): cv.string,
                vol.Required("name"): cv.string,
                vol.Optional("is_kit", default=False): cv.boolean,
                vol.Optional("parent_tool_num"): cv.string,
                vol.Optional("manufacturer"): cv.string,
                vol.Optional("mpn"): cv.string,
                vol.Optional("serial_num"): cv.string,
                vol.Optional("consumable_sku"): cv.string,
                vol.Optional("home_location_code"): cv.string,
                vol.Optional("current_location_code"): cv.string,
                vol.Optional("owner"): cv.string,
                vol.Optional("home_base"): cv.string,
                vol.Optional("cal_due_date"): cv.string,
                vol.Optional("cal_interval_days"): vol.Coerce(int),
                vol.Optional("barcode"): cv.string,
                vol.Optional("cert_ref"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_CHECKOUT_TOOL,
        handle_checkout_tool,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("tool_num"): cv.string,
                vol.Optional("user_name"): cv.string,
                vol.Optional("target"): cv.string,
                vol.Optional("wo_number"): cv.string,
                vol.Optional("current_location_code"): cv.string,
                vol.Optional("cascade_subtools", default=True): cv.boolean,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_CHECKIN_TOOL,
        handle_checkin_tool,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("tool_num"): cv.string,
                vol.Optional("user_name"): cv.string,
                vol.Optional("current_location_code"): cv.string,
                vol.Optional("return_to_home_location", default=True): cv.boolean,
                vol.Optional("cascade_subtools", default=True): cv.boolean,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_TOOL_STATUS,
        handle_set_tool_status,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("tool_num"): cv.string,
                vol.Required("status"): vol.In(VALID_TOOL_STATUSES),
                vol.Optional("current_location_code"): cv.string,
                vol.Optional("cal_due_date"): cv.string,
                vol.Optional("reset_cal_from_today", default=False): cv.boolean,
                vol.Optional("cert_ref"): cv.string,
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_DELETE_TOOL,
        handle_delete_tool,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("tool_num"): cv.string,
                vol.Optional("force_purge", default=False): cv.boolean,
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_CREATE_WORK_ORDER,
        handle_create_wo,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Optional("wo_number"): cv.string,
                vol.Required("title"): cv.string,
                vol.Optional("asset_identifier"): cv.string,
                vol.Optional("client_name"): cv.string,
                vol.Optional("due_date"): cv.string,
                vol.Optional("user_name"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_WORK_ORDER_STATUS,
        handle_set_wo_status,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Required("wo_number"): cv.string,
                vol.Required("status"): vol.In(VALID_WO_STATUSES),
                vol.Optional("meter_out"): vol.Coerce(float),
                vol.Optional("user_name"): cv.string,
                vol.Optional("notes"): cv.string,
            }
        ),
    )

    hass.services.async_register(
        DOMAIN,
        SERVICE_CONFIGURE_WO_NUMBERING,
        handle_configure_wo_numbering,
        schema=vol.Schema(
            {
                vol.Optional("entry_id"): cv.string,
                vol.Optional("pattern"): cv.string,
                vol.Optional("reset_period"): vol.In(VALID_WO_RESET_PERIODS),
                vol.Optional("next_seq"): vol.All(vol.Coerce(int), vol.Range(min=1)),
                vol.Optional("user_name"): cv.string,
                vol.Optional("admin_pin"): cv.string,
            }
        ),
    )


@callback
def _async_on_entity_created(hass: HomeAssistant, event: Event) -> None:
    """Catch newly created shopcrib helpers on the fly."""
    if event.data.get("action") != "create":
        return
    entity_id = event.data.get("entity_id", "")
    if DOMAIN in entity_id:
        async_ensure_shopcrib_helper_category(hass)


@callback
def async_ensure_shopcrib_helper_category(hass: HomeAssistant) -> None:
    """Ensure the 'ShopCrib' Helpers category exists and assign ungrouped shopcrib helpers."""
    cat_reg = cr.async_get(hass)
    ent_reg = er.async_get(hass)

    shopcrib_cat = next(
        (
            cat
            for cat in cat_reg.async_list_categories(scope="helpers")
            if cat.name.lower() == DOMAIN
        ),
        None,
    )
    if shopcrib_cat is None:
        shopcrib_cat = cat_reg.async_create(
            name="ShopCrib",
            scope="helpers",
            icon="mdi:toolbox-outline",
        )

    for reg_entry in list(ent_reg.entities.values()):
        is_shopcrib_helper = reg_entry.platform == DOMAIN or (
            reg_entry.domain in HELPER_DOMAINS and DOMAIN in reg_entry.entity_id
        )
        if not is_shopcrib_helper:
            continue

        current_cats = dict(reg_entry.categories) if reg_entry.categories else {}
        if "helpers" not in current_cats:
            current_cats["helpers"] = shopcrib_cat.category_id
            ent_reg.async_update_entity(reg_entry.entity_id, categories=current_cats)
