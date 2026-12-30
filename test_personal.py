"""Exercise the actual CLI switch logic against an in-memory NetworkManager."""

import runpy
import unittest
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

import udp

v = runpy.run_path("vpn")["main"].__globals__


class PersonalVPN(unittest.TestCase):
    uid = "00000000-0000-4000-8000-000000000002"
    target = "JP#2@192.0.2.2:51820"

    def setUp(self):
        self.active = self.uid
        self.kind = "vpn"
        self.filename = "/etc/NetworkManager/system-connections/Personal.nmconnection"
        self.changes = []
        self.backend = Mock()
        self.backend.saved_password.return_value = "proton-only"
        self.backend.endpoint.return_value = "192.0.2.2"
        self.backend.trial.return_value = nullcontext()
        self.login = Mock(return_value=(51820, 1))
        self.measure = Mock(return_value=[[2600, 100]] * 2)
        self.log = StringIO()
        self.recover = Mock()
        for ctx in (
            patch("preflight.uplink", return_value="eth0"),
            patch("preflight.login", self.login),
            patch("records.remember"),
            patch.dict(
                v,
                run=self.nmcli,
                measure=self.measure,
                save=Mock(),
                recover=self.recover,
                report=Mock(),
            ),
            redirect_stdout(self.log),
        ):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)

    def nmcli(self, *args, **kwargs):
        self.assertEqual(args[0], "nmcli")
        self.assertNotIn("proton-only", str(args))
        if args[1] == "-t":
            if not self.active:
                return ""
            if args[3] == "NAME,TYPE":
                dev = "tun0:tun\n" if self.kind == "vpn" else ""
                return dev + f"Home VPN (2):{self.kind}"
            if args[3] == "NAME,TYPE,UUID":
                return f"Home VPN (2):{self.kind}:{self.active}"
            self.assertEqual(args[3], "UUID,TYPE,STATE,FILENAME")
            return f"{self.active}:{self.kind}:activated:{self.filename}"
        self.assertEqual(args[-2:], ("uuid", self.uid))
        self.assertNotIn("passwd-file", args)
        action = args[-3]
        self.changes.append(action)
        if action == "down":
            self.assertEqual(self.active, self.uid)
            self.active = ""
        else:
            self.assertEqual(action, "up")
            self.assertFalse(self.active)
            self.active = self.uid
        return ""

    def batch(self, consent=None):
        v["batch_speed"](self.backend, [(1, self.target)], 2, switch_from=consent)

    def test_no_consent_or_wrong_profile(self):
        for consent in (None, "other"):
            with self.assertRaises(RuntimeError):
                self.batch(consent)
        self.filename = ""
        with self.assertRaisesRegex(RuntimeError, "saved"):
            self.batch(self.uid)
        self.assertFalse(self.changes)
        self.login.assert_not_called()

    def test_unreachable_server_keeps_home_vpn(self):
        self.login.return_value = None
        self.batch(self.uid)
        self.assertFalse(self.changes)
        self.assertIn("unchanged", self.log.getvalue())

    def test_recheck_profile_changed(self):
        def changed(*args):
            self.active = "other"
            return 51820, 1

        self.login.side_effect = changed
        with self.assertRaisesRegex(RuntimeError, "changed"):
            self.batch(self.uid)
        self.assertFalse(self.changes)

    def test_single_server_comparison_restores(self):
        self.batch(self.uid)
        self.measure.assert_called_once_with(2)
        self.assertEqual(self.changes, ["down", "up"])
        self.backend.activate.assert_not_called()
        self.assertIn("Personal VPN reconnected", self.log.getvalue())

    def test_cancel_restores_wireguard(self):
        self.kind = "wireguard"
        self.measure.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.batch(self.uid)
        self.assertEqual(self.changes, ["down", "up"])
        self.backend.activate.assert_not_called()

    def test_another_profile_appears(self):
        def changed(n):
            self.active = "other"
            return [[2000, 200]] * n

        self.measure.side_effect = changed
        with self.assertRaisesRegex(RuntimeError, "reconnect manually"):
            self.batch(self.uid)
        self.assertEqual(self.changes, ["down"])
        self.recover.assert_not_called()

    def test_connect_keeps_proton_on_success(self):
        v["checked_switch"](self.backend, "proton-only", self.target, 2, self.uid)
        self.assertEqual(self.changes, ["down"])
        self.backend.trial.assert_called_once_with(
            self.target, "proton-only", keep=True
        )

    def test_failed_connect_restores(self):
        self.backend.trial.side_effect = RuntimeError("connect failed")
        with self.assertRaisesRegex(RuntimeError, "connect failed"):
            v["checked_switch"](self.backend, "proton-only", self.target, 2, self.uid)
        self.assertEqual(self.changes, ["down", "up"])
        self.recover.assert_not_called()

    def test_multiple_or_external_tunnels_block_switch(self):
        for active in ("tun0:tun", "Home VPN (2):vpn\nother:wireguard"):
            with (
                patch.dict(v, run=Mock(return_value=active)),
                self.assertRaises(RuntimeError),
            ):
                self.batch(self.uid)
        self.login.assert_not_called()

    def test_custom_wireguard_name(self):
        with patch.dict(
            v,
            run=Mock(
                side_effect=[
                    '[{"dev":"home"}]',
                    '[{"linkinfo":{"info_kind":"wireguard"}}]',
                ]
            ),
        ):
            self.assertEqual(v["tunnel"](), "home")

    def test_secret_error_guidance(self):
        backend = udp.UDP.__new__(udp.UDP)
        with (
            patch(
                "udp.subprocess.run",
                return_value=Mock(returncode=1, stderr="Failed to retrieve secrets"),
            ),
            self.assertRaisesRegex(RuntimeError, "keyring"),
        ):
            backend.activate("test", "proton-only")

    def test_single_selected_id_through_cli(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with (
            TemporaryDirectory() as folder,
            patch.dict(v, STATE=Path(folder)),
            patch("udp.UDP", return_value=self.backend),
            patch("discovery.available", return_value=[(5, self.target, 1)]),
            patch(
                "sys.argv",
                [
                    "vpn",
                    "speed",
                    "5",
                    "--switch",
                    "--switch-from",
                    self.uid,
                    "--samples",
                    "2",
                ],
            ),
        ):
            v["main"]()
        self.measure.assert_called_once_with(2)
        self.assertEqual(self.changes, ["down", "up"])

    def test_tun_teardown(self):
        with (
            patch.dict(v, active_vpns=Mock(side_effect=[["tun0:tun"], []])),
            patch("time.sleep"),
        ):
            self.assertFalse(v["remaining_tunnels"]())

    def test_failed_reconnect_never_uses_proton_recovery(self):
        self.active = ""
        with (
            patch.dict(v, run=Mock(side_effect=["", RuntimeError("no credentials")])),
            self.assertRaisesRegex(RuntimeError, "reconnect manually"),
        ):
            v["restore_personal"](self.uid)
        self.recover.assert_not_called()
        self.backend.activate.assert_not_called()
