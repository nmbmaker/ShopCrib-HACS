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
                    CONF_EXPIRY_WARN
