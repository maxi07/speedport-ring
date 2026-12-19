"""Setup form for Speedport SIP ring events."""

from __future__ import annotations

import socket

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.selector import (
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .const import (
    CONF_AUTH_USERNAME,
    CONF_DEVICE_NAME,
    CONF_LISTEN_PORT,
    CONF_MODE,
    CONF_REGISTRAR,
    CONF_REGISTRAR_PORT,
    CONF_RELAY_TOKEN,
    DEFAULT_DEVICE_NAME,
    DEFAULT_LISTEN_PORT,
    DEFAULT_REGISTRAR,
    DEFAULT_REGISTRAR_PORT,
    DOMAIN,
    MODE_DIRECT,
    MODE_RELAY,
)
from .sip import validate_configuration


class SpeedportRingConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(step_id="user", menu_options=["relay", "direct"])

    async def async_step_relay(self, user_input=None):
        errors = {}
        if user_input is not None:
            token = user_input[CONF_RELAY_TOKEN]
            if (
                not 32 <= len(token) <= 128
                or not token.isascii()
                or not token.isalnum()
            ):
                errors[CONF_RELAY_TOKEN] = "invalid_token"
            elif any(
                item.data.get(CONF_MODE, MODE_DIRECT) == MODE_DIRECT
                for item in self._async_current_entries()
            ):
                errors["base"] = "direct_exists"
            else:
                await self.async_set_unique_id("speedport_ring_relay")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=user_input[CONF_DEVICE_NAME],
                    data={**user_input, CONF_MODE: MODE_RELAY},
                )
        return self.async_show_form(
            step_id="relay",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_NAME, default=DEFAULT_DEVICE_NAME): str,
                    vol.Required(CONF_RELAY_TOKEN): TextSelector(
                        TextSelectorConfig(type=TextSelectorType.PASSWORD)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_direct(self, user_input=None):
        errors = {}
        if user_input is not None:
            if any(
                item.data.get(CONF_MODE) == MODE_RELAY
                for item in self._async_current_entries()
            ):
                return self.async_abort(reason="relay_exists")
            try:
                validate_configuration(user_input)
            except ValueError:
                errors["base"] = "invalid_sip_config"
            try:
                await self.hass.async_add_executor_job(
                    socket.gethostbyname, user_input[CONF_REGISTRAR]
                )
            except OSError:
                errors[CONF_REGISTRAR] = "cannot_resolve"
            if not errors:
                await self.async_set_unique_id(
                    f"{user_input[CONF_REGISTRAR]}:{user_input[CONF_REGISTRAR_PORT]}:"
                    f"{user_input[CONF_USERNAME]}"
                )
                self._abort_if_unique_id_configured()
                if any(
                    item.data.get(CONF_LISTEN_PORT) == user_input[CONF_LISTEN_PORT]
                    for item in self._async_current_entries()
                ):
                    errors["base"] = "listen_port_in_use"
                else:
                    return self.async_create_entry(
                        title=user_input[CONF_DEVICE_NAME],
                        data={**user_input, CONF_MODE: MODE_DIRECT},
                    )
        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_NAME, default=DEFAULT_DEVICE_NAME): str,
                vol.Required(CONF_REGISTRAR, default=DEFAULT_REGISTRAR): str,
                vol.Required(
                    CONF_REGISTRAR_PORT, default=DEFAULT_REGISTRAR_PORT
                ): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
                vol.Required(CONF_USERNAME): str,
                vol.Required(CONF_AUTH_USERNAME): str,
                vol.Required(CONF_PASSWORD): str,
                vol.Required(CONF_LISTEN_PORT, default=DEFAULT_LISTEN_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1024, max=65535)
                ),
            }
        )
        return self.async_show_form(step_id="direct", data_schema=schema, errors=errors)
