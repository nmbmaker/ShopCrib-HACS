"""Constants for the ShopCrib integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "shopcrib"
SCHEMA_VERSION = 8

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.TODO,
    Platform.CALENDAR,
]

# Valid tool & kit lifecycle states
VALID_TOOL_STATUSES: tuple[str, ...] = (
    "available",
    "checked_out",
    "out_for_cal",
    "damaged",
    "lost",
    "retired",
)

# Valid serialized part lifecycle states & physical conditions
VALID_PART_STATUSES: tuple[str, ...] = (
    "in_stock",
    "reserved",
    "installed",
    "out_for_repair",
    "core_returned",
    "scrapped",
)

VALID_PART_CONDITIONS: tuple[str, ...] = (
    "new",
    "overhauled",
    "serviceable",
    "as_removed",
    "unserviceable",
)

# Valid Work Order statuses, reset periods & Shop User roles
VALID_WO_STATUSES: tuple[str, ...] = (
    "draft",
    "open",
    "in_progress",
    "awaiting_parts",
    "completed",
    "cancelled",
)

VALID_WO_RESET_PERIODS: tuple[str, ...] = (
    "yearly",
    "monthly",
    "never",
)

VALID_USER_ROLES: tuple[str, ...] = (
    "viewer",
    "tech",
    "inspector",
    "admin",
)

# Configuration & Options keys
CONF_CRIB_NAME = "crib_name"
CONF_EXPIRY_WARN_DAYS = "expiry_warn_days"
CONF_CAL_WARN_DAYS = "cal_warn_days"
CONF_CURRENCY = "currency"
CONF_WO_PATTERN = "wo_pattern"
CONF_WO_RESET_PERIOD = "wo_reset_period"
CONF_SMTP_HOST = "smtp_host"
CONF_SMTP_PORT = "smtp_port"
CONF_SMTP_USER = "smtp_user"
CONF_SMTP_PASSWORD = "smtp_password"
CONF_SMTP_SENDER = "smtp_sender"

DEFAULT_EXPIRY_WARN_DAYS = 30
DEFAULT_CAL_WARN_DAYS = 30
DEFAULT_CURRENCY = "USD"
DEFAULT_WO_PATTERN = "{YYYY}-{SEQ:5}"
DEFAULT_WO_RESET_PERIOD = "yearly"
DEFAULT_SMTP_PORT = 587

# Service Names
SERVICE_UPSERT_USER = "upsert_shop_user"
SERVICE_DELETE_USER = "delete_shop_user"
SERVICE_UPSERT_ITEM = "upsert_item"
SERVICE_ADJUST_STOCK = "adjust_stock"
SERVICE_DELETE_ITEM = "delete_item"
SERVICE_UPSERT_ITEM_MPN = "upsert_item_mpn"
SERVICE_DELETE_ITEM_MPN = "delete_item_mpn"
SERVICE_MERGE_ITEMS = "merge_items"
SERVICE_UNMERGE_MPN = "unmerge_mpn"
SERVICE_UPSERT_SERIALIZED_PART = "upsert_serialized_part"
SERVICE_SET_SERIALIZED_PART_STATUS = "set_serialized_part_status"
SERVICE_DELETE_SERIALIZED_PART = "delete_serialized_part"
SERVICE_UPSERT_TOOL = "upsert_tool"
SERVICE_CHECKOUT_TOOL = "checkout_tool"
SERVICE_CHECKIN_TOOL = "checkin_tool"
SERVICE_SET_TOOL_STATUS = "set_tool_status"
SERVICE_DELETE_TOOL = "delete_tool"
SERVICE_CREATE_WORK_ORDER = "create_work_order"
SERVICE_SET_WORK_ORDER_STATUS = "set_work_order_status"
SERVICE_CONFIGURE_WO_NUMBERING = "configure_wo_numbering"
