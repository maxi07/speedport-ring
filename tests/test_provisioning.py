"""Private atomic configuration handoff; no real HA or SIP account required."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
package = types.ModuleType("speedport_ring")
package.__path__ = [str(ROOT / "custom_components" / "speedport_ring")]
sys.modules.setdefault("speedport_ring", package)

from speedport_ring import provisioning

spec = importlib.util.spec_from_file_location(
    "provisioning_sidecar", ROOT / "sidecar" / "relay.py"
)
sidecar = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sidecar)

CONFIG = {
    "registrar": "192.0.2.1",
    "registrar_port": 5060,
    "listen_port": 5062,
    "username": "**71",
    "auth_username": "test",
    "password": "test-password",
    "relay_token": "s" * 40,
    "device_name": "Not sent to sidecar",
}
CHECK_USER = provisioning.check_provisioning_user


class ProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.target = Path(self.directory.name) / "sidecar" / "entry"
        self.addCleanup(patch.stopall)
        patch.object(provisioning, "check_provisioning_user").start()
        patch.object(provisioning.os, "chown").start()
        patch.object(provisioning.os, "fchown").start()

    def test_atomic_file_permissions_format_and_readonly_consumption(self):
        provisioning.provision(str(self.target), CONFIG)
        path = self.target / "config.json"
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        data = json.loads(path.read_text())
        self.assertEqual(set(data), {"version", "sip", "token"})
        self.assertNotIn("device_name", data["sip"])
        self.assertEqual(list(self.target.iterdir()), [path])
        with patch.dict(os.environ, {"SPEEDPORT_MANAGED_CONFIG": str(path)}):
            config, token = sidecar.read_configuration()
            self.assertEqual(config["password"], "test-password")
            self.assertEqual(token, "s" * 40)
            provisioning.provision(str(self.target), {**CONFIG, "password": "updated"})
            self.assertEqual(sidecar.read_configuration()[0]["password"], "updated")
        provisioning.remove_configuration(str(self.target))
        self.assertTrue(self.target.is_dir())
        self.assertFalse(path.exists())

    def test_failed_replace_preserves_previous_configuration(self):
        provisioning.provision(str(self.target), CONFIG)
        with (
            patch.object(
                provisioning.os, "replace", side_effect=OSError("test failure")
            ),
            self.assertRaises(OSError),
        ):
            provisioning.provision(str(self.target), {**CONFIG, "password": "new"})
        self.assertEqual(
            json.loads((self.target / "config.json").read_text())["sip"]["password"],
            "test-password",
        )
        self.assertEqual(len(list(self.target.iterdir())), 1)

    def test_symlink_directory_cannot_redirect_credential_write(self):
        self.target.parent.mkdir()
        outside = Path(self.directory.name) / "outside"
        outside.mkdir()
        self.target.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            provisioning.provision(str(self.target), CONFIG)
        self.assertEqual(list(outside.iterdir()), [])

    def test_sidecar_rejects_world_readable_files_and_symlinks(self):
        provisioning.provision(str(self.target), CONFIG)
        path = self.target / "config.json"
        path.chmod(0o644)
        with (
            patch.dict(os.environ, {"SPEEDPORT_MANAGED_CONFIG": str(path)}),
            self.assertRaises(PermissionError),
        ):
            sidecar.read_configuration()

        link = self.target / "link.json"
        link.symlink_to(path)
        with (
            patch.dict(os.environ, {"SPEEDPORT_MANAGED_CONFIG": str(link)}),
            self.assertRaises(OSError),
        ):
            sidecar.read_configuration()

    def test_unsupported_ha_uid_cannot_provision_credentials(self):
        with (
            patch.object(provisioning.os, "geteuid", return_value=1000),
            self.assertRaises(PermissionError),
        ):
            CHECK_USER()


if __name__ == "__main__":
    unittest.main()
