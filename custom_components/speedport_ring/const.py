"""Constants for the Speedport ring integration."""

from datetime import timedelta

DOMAIN = "speedport_ring"
PLATFORMS = ["event", "binary_sensor"]
CONF_REGISTRAR = "registrar"
CONF_REGISTRAR_PORT = "registrar_port"
CONF_USERNAME = "username"
CONF_AUTH_USERNAME = "auth_username"
CONF_PASSWORD = "password"
CONF_LISTEN_PORT = "listen_port"
CONF_DEVICE_NAME = "device_name"
CONF_MODE = "mode"
CONF_RELAY_TOKEN = "relay_token"
CONF_MANAGED = "managed"
MANAGED_DIRECTORY = "speedport_ring_sidecar"
SIDECAR_UID = 65532
SIDECAR_GID = 65532
MODE_DIRECT = "direct"
MODE_RELAY = "relay"
WEBHOOK_ID = "speedport_ring"
RELAY_TIMEOUT = 45
DEFAULT_REGISTRAR = "speedport.ip"
DEFAULT_REGISTRAR_PORT = 5060
DEFAULT_LISTEN_PORT = 5062
DEFAULT_DEVICE_NAME = "Speedport Anruf"
REGISTER_EXPIRES = timedelta(hours=1)
REGISTER_RETRY = timedelta(seconds=30)
CALL_TIMEOUT = timedelta(minutes=2)


def event_unique_id(entry_id: str) -> str:
    return f"speedport_ring_{entry_id}"
