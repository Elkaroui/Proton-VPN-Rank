"""Private profile, NetworkManager transition and recovery tests without real tunnels."""

import contextlib
import io
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import personal

v = runpy.run_path("vpn")["main"].__globals__


class Devices(unittest.TestCase):
    def test_saved_excludes_temporary_and_non_vpn(self):
        data = """A:vpn:Home\\: Two:/etc/NetworkManager/A
B:wireguard:Test:/run/NetworkManager/B
C:ethernet:LAN:/etc/NetworkManager/C
D:vpn:VPNRank-temp:/etc/NetworkManager/D
E:wireguard:Mobile:/etc/NetworkManager/E"""
        with patch("subprocess.check_output", return_value=data):
            self.assertEqual(
                personal.saved(),
                {"A": ("Home: Two", "vpn"), "E": ("Mobile", "wireguard")},
            )

    def test_profile_privacy(self):
        with (
            tempfile.TemporaryDirectory() as root,
            patch.object(personal, "PROFILES", Path(root)),
        ):
            path = Path(root) / "Phone.conf"
            data = b"[Interface]\nPrivateKey = secret\n[Peer]\nPublicKey = public\nEndpoint = example.com:1234"
            path.write_bytes(data)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                personal.read_profile(path)
            path.chmod(0o600)
            self.assertEqual(personal.read_profile(path), data)
            link = path.with_name("Other.conf")
            link.symlink_to(path)
            self.assertEqual(personal.profiles(), [path])
            with self.assertRaises(OSError):
                personal.read_profile(link)
            path.write_bytes(b"not a profile")
            with self.assertRaises(ValueError):
                personal.read_profile(path)
            with self.assertRaises(ValueError):
                personal.read_profile(Path("/tmp/example.conf"))

    def test_expiry_checks_only_certificate(self):
        with patch(
            "subprocess.check_output",
            return_value=b"notAfter=Apr 17 08:30:00 2020 GMT\n",
        ) as openssl:
            self.assertEqual(
                personal.expires(b"<cert>public</cert><key>private</key>"),
                "Expired 2020-04-17",
            )
            self.assertEqual(openssl.call_args.kwargs["input"], b"public")

    def test_no_lan_counters(self):
        with patch(
            "subprocess.check_output",
            side_effect=[b'[{"dev":"eth0"}]', b'[{"stats64":{}}]'],
        ):
            self.assertIn("No default", personal.tunnel_stats())
        with patch(
            "subprocess.check_output", side_effect=subprocess.TimeoutExpired("ip", 3)
        ):
            self.assertIn("unavailable", personal.tunnel_stats())


class ChangeSaved(unittest.TestCase):
    def setUp(self):
        self.active = "one"
        self.calls = []
        self.profiles = {"one": ("Old", "vpn"), "two": ("New", "wireguard")}
        self.measure = Mock(return_value=[[3400, 210]])
        self.ctx = contextlib.ExitStack()
        self.addCleanup(self.ctx.close)
        self.ctx.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.ctx.enter_context(patch("personal.saved", return_value=self.profiles))
        self.ctx.enter_context(
            patch.dict(v, run=self.command, measure=self.measure, report=Mock())
        )

    def command(self, *args, **kwargs):
        if args[1] == "-g":
            return self.active
        if args[1] == "-t":
            if not self.active:
                return ""
            name, kind = self.profiles[self.active]
            return {
                "NAME,TYPE": f"{name}:{kind}",
                "NAME,TYPE,UUID": f"{name}:{kind}:{self.active}",
                "UUID,TYPE,STATE,FILENAME": f"{self.active}:{kind}:activated:/etc/nm/{name}",
            }[args[3]]
        action, _, uid = args[-3:]
        self.calls.append((action, uid))
        self.active = uid if action == "up" else ""
        return ""

    def test_success_keeps_target(self):
        v["connect_saved"]("two", "one")
        self.assertEqual(self.active, "two")
        self.measure.assert_called_once_with(1)

    def test_changed_or_unconfirmed_start(self):
        for start in (None, "deleted", "two"):
            with self.assertRaises(RuntimeError):
                v["connect_saved"]("two", start)
        self.assertFalse(self.calls)

    def test_failed_transfer_restores_previous(self):
        self.measure.return_value = [[0, 0]]
        with self.assertRaises(RuntimeError):
            v["connect_saved"]("two", "one")
        self.assertEqual(
            self.calls, [("down", "one"), ("up", "two"), ("down", "two"), ("up", "one")]
        )

    def test_interrupted_reconnect(self):
        self.measure.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            v["connect_saved"]("two", "one")
        self.assertEqual(self.active, "one")
