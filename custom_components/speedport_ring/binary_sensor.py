"""A live ringing state, reset when the call ends or SIP becomes unavailable."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_DEVICE_NAME, DOMAIN
from .relay import RelayClient
from .sip import SIPDoorbellClient


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(
        [SpeedportRingingSensor(entry, hass.data[DOMAIN][entry.entry_id])]
    )


class SpeedportRingingSensor(BinarySensorEntity):
    _attr_has_entity_name = True
    _attr_name = "Klingelt"
    _attr_icon = "mdi:phone-ring"
    _attr_suggested_object_id = "speedport_ring_ringing"

    def __init__(
        self, entry: ConfigEntry, client: SIPDoorbellClient | RelayClient
    ) -> None:
        self._client = client
        self._attr_unique_id = f"speedport_ring_ringing_{entry.entry_id}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry.entry_id)},
            "manufacturer": "Telekom",
            "model": "Speedport SIP",
            "name": entry.data[CONF_DEVICE_NAME],
        }

    @property
    def available(self) -> bool:
        return self._client.registered

    @property
    def is_on(self) -> bool:
        return self._client.active_call_count > 0

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._client.add_availability_listener(self._handle_state))

    @callback
    def _handle_state(self) -> None:
        self.async_write_ha_state()
