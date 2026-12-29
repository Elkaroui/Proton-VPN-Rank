import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import dbus

import discovery
import provision
import records
import udp


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for mock in (
            patch.object(provision, "SETUP", self.root / "setup.json"),
            patch.object(provision, "PROTON_CACHE", self.root / "cache.json"),
            patch.object(records, "STATE", self.root),
            patch.object(
                provision, "keyring", return_value=("fixture-user", "fixture-password")
            ),
            patch.object(udp.dbus, "SystemBus"),
            patch.object(udp.dbus, "Interface"),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.text = (
            "client\nproto udp\nremote 8.8.8.8 5060\nremote-cert-tls server\nauth-user-pass\n"
            "up /ignore-this\n<ca>\n-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n</ca>\n"
            "<tls-crypt>\n# fixture\n-----BEGIN OpenVPN Static key V1-----\n"
            + ("a" * 32 + "\n") * 16
            + "-----END OpenVPN Static key V1-----\n</tls-crypt>\n"
        )
        self.file = self.root / "example.ovpn"
        self.file.write_text(self.text)

    def read(self):
        with patch.object(
            provision, "PROTON_ROOT", hashlib.sha256(bytes(3)).hexdigest()
        ):
            return provision.read_profile(self.file)

    def install(self, online=False):
        return provision.install(
            self.read(), "fixture-user", "fixture-password", 2, online
        )

    def test_reject_unsupported_import(self):
        with self.assertRaisesRegex(ValueError, "root"):
            provision.read_profile(self.file)
        for old, new in [
            ("proto udp", "proto tcp"),
            ("8.8.8.8", "127.0.0.1"),
            ("auth-user-pass", "auth-user-pass file"),
            ("remote-cert-tls server", ""),
            ("5060", "23"),
            ("client", "verify-x509-name expected name"),
        ]:
            self.file.write_text(self.text.replace(old, new))
            with self.assertRaises(ValueError):
                self.read()

    def test_credentials_not_written(self):
        info = self.install()
        self.assertEqual(provision.SETUP.stat().st_mode & 0o777, 0o600)
        self.assertEqual(provision.folder(info).stat().st_mode & 0o777, 0o700)
        for path in self.root.rglob("*"):
            if path.is_file() and path != self.file:
                content = path.read_text()
                for value in ["fixture-user", "fixture-password", "ignore-this"]:
                    self.assertNotIn(value, content)
        for value in ("", "bad\nline", "bad\0value"):
            with self.assertRaises(ValueError):
                provision.validate("user", value)

    def test_offline_networkmanager_settings(self):
        self.install()
        self.file.unlink()
        b = udp.UDP("unused", self.root / "missing.json")
        self.assertTrue(b.standalone)
        self.assertFalse(b.remotes())
        self.assertEqual(b.saved_password(), "fixture-password")
        target = discovery.catalog(b)
        self.assertEqual(
            discovery.plan(target, imported_ports=b.imported_ports),
            [("XX#1", "8.8.8.8", (5060,))],
        )
        records.log_login("XX#1", "8.8.8.8", 5060, True)
        self.assertFalse(discovery.plan(target, imported_ports=b.imported_ports))
        key = next(discovery.available(b))[1]
        b.configure(key)
        msg = dbus.lowlevel.MethodCallMessage(
            udp.NM, udp.SETTINGS, udp.NM + ".Settings", "AddConnectionUnsaved"
        )
        msg.append(b.trial_cfg, signature="a{sa{sv}}")
        data = msg.get_args_list()[0]["vpn"]["data"]
        self.assertEqual(data["username"], "fixture-user")
        self.assertEqual(data["remote"], "8.8.8.8:5060")
        self.assertEqual(data["remote-cert-tls"], "server")
        self.assertNotIn("fixture-password", str(data))
        b.manager.AddConnectionUnsaved.assert_not_called()
        with self.assertRaises(RuntimeError):
            b.endpoint("XX#1@8.8.8.8:80")

    def test_failed_keyring_preserves_previous(self):
        previous = self.install()
        with (
            patch.object(provision, "keyring", side_effect=RuntimeError("locked")),
            self.assertRaises(RuntimeError),
        ):
            self.install()
        self.assertEqual(json.loads(provision.SETUP.read_text()), previous)
        self.assertEqual(len(list(self.root.glob("profile-*"))), 1)

    def test_refresh_failure_and_recovery(self):
        with patch.object(provision, "download", side_effect=RuntimeError("offline")):
            data = self.install(True)
            self.assertEqual(data["Source"], "Imported profile")
            with self.assertRaises(RuntimeError):
                provision.refresh()
            self.assertEqual(json.loads(provision.SETUP.read_text()), data)
        with patch.object(
            provision,
            "download",
            return_value=[provision.server("US#5", "City", ["8.8.8.8"], 2)],
        ):
            self.assertEqual(provision.refresh()["Source"], "Gluetun")
        self.assertIn("US#5", udp.UDP("unused", None).servers)

    def test_filter_catalog(self):
        base = {
            "vpn": "openvpn",
            "udp": True,
            "server_name": "JP#3",
            "ips": ["1.1.1.1", "::1", "192.168.0.1"],
        }
        raw = {
            "servers": [
                base,
                dict(base, free=True, server_name="JP-FREE#5"),
                dict(base, secure_core=True),
                dict(base, tor=True),
                dict(base, vpn="wireguard"),
                dict(base, udp=False),
                dict(base, server_name="bad"),
                dict(base, ips=["10.1.2.3"]),
            ]
        }
        rows = provision.catalog(raw, 2)
        self.assertEqual(len(rows), 2)
        self.assertEqual(len(rows[0]["Servers"]), 1)
        self.assertEqual(provision.catalog(raw, 0), [rows[1]])
        with (
            patch("provision.subprocess.run", return_value=Mock(stdout=b"{}")),
            self.assertRaises(RuntimeError),
        ):
            provision.download(2)

    def test_installed_material_must_match_both_pins(self):
        ca, key, _ = self.read()
        constants = self.root / "connection/constants.py"
        module = self.root / "backend/networkmanager/protocol/openvpn/openvpn.py"
        for path in (constants, module):
            path.parent.mkdir(parents=True)
        with (
            patch.object(provision, "package_locations", return_value=[self.root]),
            patch.object(
                provision, "PROTON_ROOT", hashlib.sha256(bytes(3)).hexdigest()
            ),
            patch.object(
                provision,
                "PROTON_TLS",
                hashlib.sha256(bytes.fromhex("aa" * 256)).hexdigest(),
            ),
        ):
            self.assertIsNone(provision.detect_profile())
            constants.write_text('raise RuntimeError()\nCA = """' + ca + '"""')
            self.assertIsNone(provision.detect_profile())
            module.write_text(key)
            self.assertEqual(provision.detect_profile(), (ca, key, {}))
            for bad in (key.replace("aa", "ab"), key + "\n" + key, key[:-1]):
                module.write_text(bad)
                self.assertIsNone(provision.detect_profile())
            module.write_text(key)
            constants.write_text(ca.replace("AAAA", "AAAB"))
            self.assertIsNone(provision.detect_profile())

    def detected_setup(self, tier=None, online=True):
        ca, key, _ = self.read()
        return provision.install(
            (ca, key, {}), "fixture-user", "fixture-password", tier, online
        )

    def cache(self, tier):
        free = provision.server("JP-FREE#1", "Tokyo", ["1.1.1.1", "127.0.0.1"], 0)
        paid = provision.server("JP#2", "Tokyo", ["8.8.8.8"], 2)
        rows = [
            free,
            paid,
            dict(free, Features=1),
            dict(free, Features=2),
            dict(free, Status=0),
        ]
        provision.PROTON_CACHE.write_text(
            json.dumps({"MaxTier": tier, "LogicalServers": rows})
        )

    @patch("provision.download")
    def test_automatic_setup_prefers_local_catalog(self, download):
        self.cache(2)
        info = self.detected_setup()
        self.assertEqual(info["Source"], "Proton cache")
        self.assertEqual(info["MaxTier"], 2)
        self.assertEqual(len(info["LogicalServers"]), 2)
        self.assertEqual(len(info["LogicalServers"][0]["Servers"]), 1)
        self.assertEqual(set(udp.UDP("unused", None).servers), {"JP-FREE#1", "JP#2"})
        self.cache(0)
        self.assertEqual(provision.refresh()["MaxTier"], 0)
        self.assertEqual(set(udp.UDP("unused", None).servers), {"JP-FREE#1"})
        self.cache(2)
        self.assertEqual(len(self.detected_setup(0)["LogicalServers"]), 1)
        self.assertEqual(provision.refresh()["MaxTier"], 0)
        download.assert_not_called()

    @patch("provision.download")
    def test_missing_cache_defaults_to_free_then_picks_up_cache(self, download):
        download.return_value = [provision.server("US-FREE#1", "City", ["8.8.8.8"], 0)]
        data = self.detected_setup()
        self.assertEqual(data["Source"], "Gluetun")
        download.assert_called_once_with(0)
        self.cache(2)
        updated = provision.refresh()
        self.assertEqual(updated["Source"], "Proton cache")
        self.assertEqual(updated["MaxTier"], 2)
        self.assertEqual(data["Profile"], updated["Profile"])
        provision.keyring.assert_called_once()

    @patch("provision.download", side_effect=RuntimeError("unreachable"))
    def test_no_list_preserves_saved_setup(self, download):
        previous = self.install()
        provision.keyring.reset_mock()
        provision.PROTON_CACHE.write_text("invalid")
        with self.assertRaisesRegex(RuntimeError, "No server list"):
            self.detected_setup(online=False)
        download.assert_not_called()
        with self.assertRaisesRegex(RuntimeError, "No server list"):
            self.detected_setup(2)
        download.assert_called_once_with(2)
        provision.keyring.assert_not_called()
        self.assertEqual(json.loads(provision.SETUP.read_text()), previous)
