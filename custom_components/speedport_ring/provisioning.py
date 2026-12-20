"""Atomically provision a private directory for the read-only SIP sidecar."""

from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .const import (
    CONF_AUTH_USERNAME,
    CONF_LISTEN_PORT,
    CONF_PASSWORD,
    CONF_REGISTRAR,
    CONF_REGISTRAR_PORT,
    CONF_RELAY_TOKEN,
    CONF_USERNAME,
    SIDECAR_GID,
    SIDECAR_UID,
)
from .sip import validate_configuration

SIP_FIELDS = (
    CONF_REGISTRAR,
    CONF_REGISTRAR_PORT,
    CONF_USERNAME,
    CONF_AUTH_USERNAME,
    CONF_PASSWORD,
    CONF_LISTEN_PORT,
)


def check_provisioning_user() -> None:
    if os.geteuid() not in {0, SIDECAR_UID}:
        raise PermissionError("Managed sidecar requires HA UID 0 or 65532")


def _check_directory(path: Path) -> None:
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise OSError("Managed sidecar path must be a real directory")


def provision(directory: str, data: Mapping[str, Any]) -> None:
    """Create only the SIP configuration and token, never other HA data."""
    check_provisioning_user()
    config = {key: data[key] for key in SIP_FIELDS}
    validate_configuration(config)
    payload = {"version": 1, "sip": config, "token": data[CONF_RELAY_TOKEN]}
    path = Path(directory)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    _check_directory(path.parent)
    path.mkdir(mode=0o700, exist_ok=True)
    _check_directory(path)
    if os.geteuid() == 0:
        os.chown(path, SIDECAR_UID, SIDECAR_GID)
    os.chmod(path, 0o700)
    # The whole directory is mounted, so replacing the file updates the mount too.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path, prefix=".config-", delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            os.fchmod(file.fileno(), 0o600)
            if os.geteuid() == 0:
                os.fchown(file.fileno(), SIDECAR_UID, SIDECAR_GID)
            json.dump(payload, file, allow_nan=False)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            temporary.unlink()
            raise
    try:
        os.replace(temporary, path / "config.json")
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def remove_configuration(directory: str) -> None:
    """Leave the mounted directory intact, but revoke its credentials."""
    path = Path(directory)
    if not path.exists():
        return
    _check_directory(path.parent)
    _check_directory(path)
    (path / "config.json").unlink(missing_ok=True)
