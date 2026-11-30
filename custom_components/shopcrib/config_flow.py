"""Config flow and Options flow for ShopCrib."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.util import slugify

from .const import (
    CONF_CAL_WARN_DAYS,
    CONF_CRIB_NAME,
    CONF_CURRENCY,
    CONF_EXPIRY_WARN_DAYS,
    CONF_SMTP_HOST,
    CONF_SMTP_PASSWORD,
    CONF_SMTP_PORT,
    CONF_SMTP_SENDER,
    CONF_SMTP_USER,
    DEFAULT_CAL_WARN_DAYS,
    DEFAULT_CURRENCY,
    DEFAULT_EXPIRY_WARN_DAYS,
    DEFAULT_SMTP_PORT,
    DOMAIN,
)


class ShopCribConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for ShopCrib."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial setup step."""
        if user_input is not None:
            crib_name = user_input[CONF_CRIB_NAME].strip()
            await self.async_set_unique_id(slugify(crib_name))
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title=crib_name,
                data={CONF_CRIB_NAME: crib_name},
                options={
                    CONF_EXPIRY_WARN_DAYS: user_input[CONF_EXPIRY_WARN_DAYS],
                    CONF_CAL_WARN_DAYS: user_input[CONF_CAL_WARN_DAYS],
                    CONF_CURRENCY: user_input[CONF_CURRENCY].strip().upper(),
                },
            )

        schema = vol.Schema(
            {
                vol.Required(CONF_CRIB_NAME, default="Main Shop"): str,
                vol.Optional(
                    CONF_EXPIRY_WARN_DAYS, default=DEFAULT_EXPIRY_WARN_DAYS
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=365)),
                vol.Optional(
                    CONF_CAL_WARN_DAYS, default=DEFAULT_CAL_WARN_DAYS
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=365)),
                vol.Optional(CONF_CURRENCY, default=DEFAULT_CURRENCY): str,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return ShopCribOptionsFlow(config_entry)


class ShopCribOptionsFlow(OptionsFlow):
    """Handle ShopCrib options (alert thresholds & invoice SMTP settings)."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        """Initialize options flow."""
        self._entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage ShopCrib options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        opts = self._entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_EXPIRY_WARN_DAYS,
                    default=opts.get(CONF_EXPIRY_WARN_DAYS, DEFAULT_EXPIRY_WARN_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=365)),
                vol.Optional(
                    CONF_CAL_WARN_DAYS,
                    default=opts.get(CONF_CAL_WARN_DAYS, DEFAULT_CAL_WARN_DAYS),
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=365)),
                vol.Optional(
                    CONF_CURRENCY, default=opts.get(CONF_CURRENCY, DEFAULT_CURRENCY)
                ): str,
                vol.Optional(
                    CONF_SMTP_HOST, default=opts.get(CONF_SMTP_HOST, "")
                ): str,
                vol.Optional(
                    CONF_SMTP_PORT, default=opts.get(CONF_SMTP_PORT, DEFAULT_SMTP_PORT)
                ): vol.Coerce(int),
                vol.Optional(
                    CONF_SMTP_USER, default=opts.get(CONF_SMTP_USER, "")
                ): str,
                vol.Optional(
                    CONF_SMTP_PASSWORD, default=opts.get(CONF_SMTP_PASSWORD, "")
                ): str,
                vol.Optional(
                    CONF_SMTP_SENDER, default=opts.get(CONF_SMTP_SENDER, "")
                ): str,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
