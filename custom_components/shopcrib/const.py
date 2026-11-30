"""Constants for the ShopCrib integration."""

from __future__ import annotations

from homeassistant.const import Platform

DOMAIN = "shopcrib"
SCHEMA_VERSION = 2

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.TODO,
    Platform.CALENDAR,
]

# Configuration & Options keys
CONF_CRIB_NAME = "crib_name"
CONF_EXPIRY_WARN_DAYS = "expiry_warn_days"
CONF_CAL_WARN_DAYS = "cal_warn_days"
CONF_CURRENCY = "currency"
CONF_SMTP_HOST = "smtp_host"
CONF_SMTP_PORT = "smtp_port"
CONF_SMTP_USER = "smtp_user"
CONF_SMTP_PASSWORD = "smtp_password"
CONF_SMTP_SENDER = "smtp_sender"

DEFAULT_EXPIRY_WARN_DAYS = 30
DEFAULT_CAL_WARN_DAYS = 30
DEFAULT_CURRENCY = "USD"
DEFAULT_SMTP_PORT = 587

# Service Names
SERVICE_UPSERT_ITEM = "upsert_item"
SERVICE_ADJUST_STOCK = "adjust_stock"
SERVICE_DELETE_ITEM = "delete_item"
SERVICE_UPSERT_TOOL = "upsert_tool"
SERVICE_CHECKOUT_TOOL = "checkout_tool"
SERVICE_CHECKIN_TOOL = "checkin_tool"
SERVICE_CREATE_WORK_ORDER = "create_work_order"
