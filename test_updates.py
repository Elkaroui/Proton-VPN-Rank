import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updates


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "VPNRank test.AppImage"
        header = b"\x7fELF\x02\x01\x01\0AI\x02" + bytes(7) + b"\x3e\0"
        self.original = header + b"old"
        self.payload = header + b"new"
        self.path.write_bytes(self.original)
        self.path.chmod(0o750)
        self.asset = {
            "name": updates.ASSET,
            "size": len(self.payload),
            "digest": "sha256:" + hashlib.sha256(self.payload).hexdigest(),
            "browser_download_url": "http://invalid.invalid/untrusted",
        }
        self.data = {
            "tag_name": "v1.10.0",
            "draft": False,
            "prerelease": False,
            "assets": [self.asset],
        }
        for ctx in (
            patch.dict(
                os.environ, APPIMAGE=str(self.path), VPNRANK_APPIMAGE=str(self.path)
            ),
            patch.object(updates, "VERSION", "1.9.9"),
            patch.object(updates, "fetch", side_effect=self.fetch),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)
        self.target = updates.Target.running()

    def fetch(self, url, limit, output=None):
        if output is None:
            self.assertEqual(url, updates.API)
            return json.dumps(self.data).encode()
        self.assertEqual(url, f"{updates.RELEASES}/download/v1.10.0/{updates.ASSET}")
        output.write(self.payload)

    def test_numeric_upgrade_preserves_permissions(self):
        self.target.install("1.10.0")
        self.assertEqual(self.path.read_bytes(), self.payload)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o750)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_no_install_for_old_unstable_or_changed_release(self):
        for number in ("1.9.8", "1.9.9", "1.10.1", "1.10.0-rc1", "latest", "../2.0.0"):
            with self.assertRaises((ValueError, RuntimeError)):
                self.target.install(number)
        for field in ("draft", "prerelease"):
            with patch.dict(self.data, {field: True}), self.assertRaises(RuntimeError):
                updates.latest()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_invalid_asset_metadata(self):
        for extra in (
            {"size": 0},
            {"size": updates.MAX_SIZE + 1},
            {"digest": None},
            {"name": "different"},
        ):
            with patch.dict(self.asset, extra), self.assertRaises(RuntimeError):
                self.target.install("1.10.0")
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_failed_download_and_checksum_leave_original(self):
        for payload in (self.original, self.original[:-2], bytes(len(self.original))):
            self.payload = payload
            with self.assertRaises(RuntimeError):
                self.target.install("1.10.0")
            self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            self.assertEqual(self.path.read_bytes(), self.original)

    def test_interrupted_download(self):
        with (
            patch.object(updates, "latest", return_value=updates.latest()),
            patch.object(updates, "fetch", side_effect=RuntimeError("offline")),
            self.assertRaisesRegex(RuntimeError, "offline"),
        ):
            self.target.install("1.10.0")
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_detects_changed_image(self):
        self.path.write_bytes(self.original + b"edited")
        with self.assertRaisesRegex(RuntimeError, "changed on disk"):
            self.target.install("1.10.0")
        self.assertEqual(self.path.read_bytes(), self.original + b"edited")

    def test_no_update_target_for_link_source_or_invalid_file(self):
        with patch.dict(os.environ, APPIMAGE=""):
            self.assertIsNone(updates.Target.running())
        link = self.path.with_name("link.AppImage")
        link.symlink_to(self.path)
        with patch.dict(os.environ, APPIMAGE=str(link), VPNRANK_APPIMAGE=str(link)):
            self.assertIsNone(updates.Target.running())
        self.path.write_bytes(b"plain file")
        self.assertIsNone(updates.Target.running())
