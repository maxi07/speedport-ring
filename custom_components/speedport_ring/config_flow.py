"""Setup form for Speedport SIP ring events."""
from __future__ import annotations

import socket
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from .const import (
    CONF_AUTH_USERNAME,
    CONF_DEVICE_NAME,
    CONF_LISTEN_PORT,
    CONF_MODE,
    CONF_RELAY_TOKEN,
    MODE_DIRECT,
    MODE_RELAY,
    CONF_REGISTRAR,
    CONF_REGISTRAR_PORT,
    DEFAULT_DEVICE_NAME,
    DEFAULT_LISTEN_PORT,
    DEFAULT_REGISTRAR,
    DEFAULT_REGISTRAR_PORT,
    DOMAIN,
)


class SpeedportRingConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            if user_input.get(CONF_MODE) == MODE_RELAY:
                token = user_input.get(CONF_RELAY_TOKEN, "")
                if not isinstance(token, str) or len(token) < 32:
                    errors[CONF_RELAY_TOKEN] = "token_too_short"
                elif self._async_current_entries():
                    errors["base"] = "entry_exists"
                else:
                    await self.async_set_unique_id("speedport_ring_relay")
                    self._abort_if_unique_id_configured()
                    return self.async_create_entry(title=user_input[CONF_DEVICE_NAME], data=user_input)
                return self.async_show_form(step_id="user", data_schema=self._schema(), errors=errors)
            if user_input.get(CONF_MODE) != MODE_DIRECT:
                errors[CONF_MODE] = "invalid_mode"
                return self.async_show_form(step_id="user", data_schema=self._schema(), errors=errors)
            if any(item.data.get(CONF_MODE, MODE_DIRECT) != MODE_RELAY for item in self._async_current_entries()):
                errors["base"] = "direct_exists"
                return self.async_show_form(step_id="user", data_schema=self._schema(), errors=errors)
            if any(not user_input.get(key) for key in (CONF_USERNAME, CONF_AUTH_USERNAME, CONF_PASSWORD)):
                errors["base"] = "missing_sip_fields"
                return self.async_show_form(step_id="user", data_schema=self._schema(), errors=errors)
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
                        title=user_input[CONF_DEVICE_NAME], data=user_input
                    )
        return self.async_show_form(step_id="user", data_schema=self._schema(), errors=errors)

    @staticmethod
    def _schema():
        return vol.Schema({
            vol.Required(CONF_MODE, default=MODE_DIRECT): vol.In([MODE_DIRECT, MODE_RELAY]),
            vol.Optional(CONF_RELAY_TOKEN): str,
            vol.Required(CONF_DEVICE_NAME, default=DEFAULT_DEVICE_NAME): str,
            vol.Optional(CONF_REGISTRAR, default=DEFAULT_REGISTRAR): str,
            vol.Optional(CONF_REGISTRAR_PORT, default=DEFAULT_REGISTRAR_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Optional(CONF_USERNAME): str,
            vol.Optional(CONF_AUTH_USERNAME): str,
            vol.Optional(CONF_PASSWORD): str,
            vol.Optional(CONF_LISTEN_PORT, default=DEFAULT_LISTEN_PORT): vol.All(vol.Coerce(int), vol.Range(min=1024, max=65535)),
        })
