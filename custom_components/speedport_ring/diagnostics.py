"""Only allowlisted registration diagnostics; no SIP packets or credentials."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    """Report sanitized registration state only."""
    client = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if client is None:
        return {"registration": {"phase": "not_running"}}
    return {
        "registration": client.registration_diagnostics,
        "registered": client.registered,
        "active_calls": client.active_call_count,
    }
