import http.client
import ipaddress
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

import mobile_profile as mobile


class Profiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.ca = self.root / "ca"
        self.ca.write_text(
            "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
        )
        self.tls = self.root / "tls"
        self.tls.write_text(
            "-----BEGIN OpenVPN Static key V1-----\n"
            + ("a" * 32 + "\n") * 16
            + "-----END OpenVPN Static key V1-----\n"
        )
        self.backend = Mock()
        self.backend.cfg = {
            "vpn": {
                "data": {
                    "ca": str(self.ca),
                    "tls-crypt": str(self.tls),
                    "username": "dummy-user",
                    "other": "up injected",
                },
                "secrets": {"password": "dummy-password"},
            }
        }
        self.backend.endpoint.return_value = "8.8.8.8"
        self.key = "US-IL#262@8.8.8.8:51820"

    @patch("mobile_profile.ssl.create_default_context")
    def test_pinned(self, validation):
        name, payload = mobile.profile(self.backend, self.key)
        validation.assert_called_once()
        self.backend.endpoint.assert_called_once_with(self.key)
        self.backend.saved_password.assert_not_called()
        self.assertEqual(name, "VPNRank-US-IL-262-51820.ovpn")
        self.assertIn(b"remote 8.8.8.8 51820\n", payload)
        self.assertIn(b"remote-cert-tls server\n", payload)
        self.assertIn(b"auth-user-pass\n", payload)
        self.assertNotIn(b"dummy", payload)
        self.assertNotIn(b"injected", payload)
        self.assertNotIn(str(self.root).encode(), payload)
        path = self.root / name
        path.write_bytes(b"old")
        path.chmod(0o644)
        mobile.save(path, payload)
        self.assertEqual(path.read_bytes(), payload)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    @patch("mobile_profile.ssl.create_default_context")
    def test_template(self, _):
        self.backend.remotes.return_value = ["8.8.8.8:80", "1.1.1.1:1194"]
        _, data = mobile.profile(self.backend, mobile.CONTROL)
        self.assertIn(b"remote-random\n", data)
        self.assertEqual(data.count(b"remote "), 2)

    def test_reject_unsafe_data(self):
        for key in [
            "UK#1",
            "UK#1@1.1.1.1:80",
            "UK#1@8.8.8.8:80\nup injected",
            "../US#9@8.8.8.8:80",
        ]:
            with self.assertRaises(ValueError):
                mobile.profile(self.backend, key)
        self.ca.write_text(self.ca.read_text() + "up injected")
        with self.assertRaises(ValueError):
            mobile.profile(self.backend, self.key)


class PhoneLink(unittest.TestCase):
    def setUp(self):
        self.share = mobile.Transfer(
            ipaddress.ip_interface("127.0.0.1/8"), "test.ovpn", b"fixture-only"
        )
        self.addCleanup(self.share.server_close)

    def start(self):
        thread = threading.Thread(target=self.share.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.share.stopped.set)
        return thread

    def request(self, path, method="GET"):
        with closing(
            http.client.HTTPConnection(self.share.authority, timeout=3)
        ) as conn:
            conn.request(method, path)
            response = conn.getresponse()
            return response, response.read()

    def test_one_download(self):
        thread = self.start()
        self.assertEqual(self.request("/wrong")[0].status, 404)
        response, data = self.request(self.share.path)
        self.assertEqual(response.status, 200)
        self.assertIn(b"Download .ovpn", data)
        self.assertNotIn(b"fixture-only", data)
        self.assertFalse(self.share.sent.is_set())
        response, data = self.request(self.share.path, "POST")
        self.assertEqual(data, b"fixture-only")
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertIn("test.ovpn", response.getheader("Content-Disposition"))
        thread.join(1)
        self.assertTrue(self.share.sent.is_set())
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.share.fileno(), -1)

    def test_stopped(self):
        thread = self.start()
        self.share.stopped.set()
        thread.join(1)
        self.assertFalse(self.share.sent.is_set())
        self.assertFalse(thread.is_alive())

    def test_expired(self):
        self.share.deadline = time.monotonic() - 1
        thread = self.start()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.share.sent.is_set())

    def test_subnet(self):
        self.assertFalse(self.share.verify_request(Mock(), ("192.168.1.4", 1111)))

    @unittest.skipUnless(
        shutil.which("qrencode") and shutil.which("zbarimg"), "QR utilities missing"
    )
    def test_camera_roundtrip(self):
        png = mobile.qr_png(self.share.url)
        decoded = subprocess.run(
            ["zbarimg", "--quiet", "--raw", "-"],
            input=png,
            capture_output=True,
            check=True,
        )
        self.assertEqual(decoded.stdout.strip().decode(), self.share.url)
