"""Speedport SIP ring events in Home Assistant."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady

from .const import (
    CONF_MANAGED,
    CONF_MODE,
    DOMAIN,
    MANAGED_DIRECTORY,
    MODE_RELAY,
    PLATFORMS,
)
from .provisioning import provision, remove_configuration
from .relay import RelayClient
from .sip import SIPDoorbellClient


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    client = (
        RelayClient(hass, entry)
        if entry.data.get(CONF_MODE) == MODE_RELAY
        else SIPDoorbellClient(entry.data)
    )
    try:
        if entry.data.get(CONF_MANAGED):
            await hass.async_add_executor_job(
                provision,
                hass.config.path(MANAGED_DIRECTORY),
                entry.data,
            )
            # Retire the entry-specific file used by 0.4.0 after the new file exists.
            await hass.async_add_executor_job(
                remove_configuration,
                hass.config.path(MANAGED_DIRECTORY, entry.entry_id),
            )
        await client.async_start()
    except OSError as err:
        await client.async_stop()
        raise ConfigEntryNotReady(f"SIP endpoint is not ready: {err}") from err
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = client
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        hass.data[DOMAIN].pop(entry.entry_id, None)
        await client.async_stop()
        raise
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    client = hass.data[DOMAIN].pop(entry.entry_id)
    await client.async_stop()
    if entry.data.get(CONF_MANAGED) and entry.disabled_by is not None:
        await async_remove_entry(hass, entry)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if entry.data.get(CONF_MANAGED):
        await hass.async_add_executor_job(
            remove_configuration, hass.config.path(MANAGED_DIRECTORY)
        )
