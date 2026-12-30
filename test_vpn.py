import runpy
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

v = runpy.run_path("vpn")["sweep"].__globals__


class Tests(unittest.TestCase):
    def test_preflight(self):
        run = Mock(side_effect=RuntimeError("Desktop app running"))
        with patch.dict(v, run=run), self.assertRaises(RuntimeError):
            v["sweep"](["JP#1"], 3)
        run.assert_called_once_with("protonvpn", "status")

    def trial(self, measure):
        calls = []

        def command(*args, **kw):
            calls.append(args)
            if args[0] == "nmcli" and args[1] == "-t":
                return v["FALLBACK"] + ":vpn" if len(calls) == 3 else ""
            if args[-1] == "status":
                return (
                    "Status: Disconnected"
                    if len(calls) == 1
                    else "Server: SG#2 in Singapore"
                )
            if args[-1] == "JP#1":
                raise RuntimeError("timeout")
            return ""

        save = Mock()
        try:
            with (
                patch.dict(v, run=command, measure=measure, save=save),
                redirect_stdout(StringIO()),
            ):
                v["sweep"](["JP#1", "SG#2"], 3)
        finally:
            self.assertEqual(calls[-1][-2:], ("up", v["FALLBACK"]))
            self.assertEqual(calls.count(("protonvpn", "disconnect")), 2)
        return save.call_args.args[0]

    def test_timeout_then_success(self):
        rows = self.trial(lambda n: [[5000, 100]] * n)
        self.assertEqual(rows["JP#1"], "Connection failed")
        self.assertEqual(rows["SG#2"], [[5000, 100]] * 3)

    def test_cancel(self):
        with self.assertRaises(KeyboardInterrupt):
            self.trial(Mock(side_effect=KeyboardInterrupt))

    def test_rank(self):
        with redirect_stdout(StringIO()):
            self.assertEqual(
                v["report"]({"JP#1": [[9000, 200], [0, 0]], "SG#2": [[1500, 90]] * 2}),
                "SG#2",
            )

    def test_no_direct_download(self):
        run = Mock(return_value='[{"dev":"enp4s0"}]')
        with patch.dict(v, run=run), self.assertRaises(RuntimeError):
            v["measure"](3)
        self.assertTrue(all(c.args[0] == "ip" for c in run.call_args_list))

    def test_udp_cleanup(self):
        import os

        import udp

        backend = udp.UDP.__new__(udp.UDP)
        backend.manager = Mock()
        backend.profile = Mock()
        backend.trial_cfg = {}
        backend.configure = Mock(return_value="trial-uuid")

        def denied(args, **kw):
            self.assertNotIn("dummy-secret", str(args))
            self.assertEqual(
                os.read(kw["pass_fds"][0], 100), b"vpn.secrets.password:dummy-secret\n"
            )
            return Mock(returncode=1, stderr="login failed")

        with (
            patch("udp.subprocess.run", side_effect=denied),
            self.assertRaisesRegex(RuntimeError, "login failed"),
            backend.trial("JP#1", "dummy-secret"),
        ):
            self.fail("Failed login must not start measurements")
        backend.profile.return_value.Delete.assert_called_once()

    def test_udp_interrupt(self):
        from contextlib import nullcontext

        backend = Mock()
        backend.trial.return_value = nullcontext()
        run = Mock(side_effect=[v["FALLBACK"] + ":vpn", "", "", ""])
        backend.endpoint.return_value = "192.0.2.1"
        with (
            patch("udp.UDP", return_value=backend),
            patch("udp.password_prompt", return_value="dummy"),
            patch("records.remember"),
            patch.dict(
                v, run=run, save=Mock(), measure=Mock(side_effect=KeyboardInterrupt)
            ),
            redirect_stdout(StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            v["sweep"](["JP#1"], 2, udp=True)
        self.assertEqual(run.call_args.args[-2:], ("up", v["FALLBACK"]))
        self.assertTrue(all(c.args[0] == "nmcli" for c in run.call_args_list))

    def test_failure_not_measured(self):
        with redirect_stdout(StringIO()) as out:
            v["report"]({"JP#1": "Connection failed", "SG#1": [[0, 0]]})
        self.assertNotIn("0.00", out.getvalue())
        self.assertIn("No usable speed", out.getvalue())

    def test_hidden_password_confirmation(self):
        import udp

        with (
            patch("udp.sys.stdin.isatty", return_value=True),
            patch("udp.getpass.getpass", return_value="dummy-secret"),
            redirect_stdout(StringIO()) as out,
        ):
            self.assertEqual(udp.password_prompt(), "dummy-secret")
        self.assertIn("Password received", out.getvalue())
        self.assertNotIn("dummy-secret", out.getvalue())

    def test_empty_paste(self):
        import udp

        with (
            patch("udp.sys.stdin.isatty", return_value=True),
            patch("udp.getpass.getpass", return_value=""),
            redirect_stdout(StringIO()),
            self.assertRaisesRegex(RuntimeError, "No password"),
        ):
            udp.password_prompt()

    def test_swiss_control(self):
        from contextlib import nullcontext

        import udp

        backend = Mock()
        backend.remotes.return_value = ["62.169.136.229:80"]
        backend.saved_password.return_value = "synthetic"
        backend.trial.return_value = nullcontext()
        run = Mock(side_effect=["activated", '[{"dev":"enp4s0"}]'])
        with (
            patch("udp.UDP", return_value=backend),
            patch.dict(
                v,
                run=run,
                recent=lambda: (["62.169.136.229:80"], set()),
                tunnel=lambda: "tun0",
                measure=Mock(return_value=[[1000, 100]] * 2),
            ),
            redirect_stdout(StringIO()) as out,
        ):
            v["control"](2, False)
        backend.trial.assert_called_once_with(udp.CONTROL, "synthetic")
        self.assertEqual(backend.control_remote, "62.169.136.229:80")
        self.assertEqual(run.call_count, 2)
        self.assertNotIn("synthetic", out.getvalue())
        self.assertIn("PASS", out.getvalue())

    def test_swiss_isolation(self):
        import udp

        backend = udp.UDP.__new__(udp.UDP)
        backend.template = Mock()
        backend.cfg = {"vpn": {"data": {"remote": udp.SWISS}}}
        backend.template.GetSettings.return_value = {
            "vpn": {"data": {}},
            "ipv4": {},
            "ipv6": {},
        }
        backend.configure(udp.CONTROL)
        self.assertEqual(backend.trial_cfg["vpn"]["data"]["remote"], udp.SWISS)
        for family in ("ipv4", "ipv6"):
            self.assertTrue(backend.trial_cfg[family]["never-default"])
            self.assertTrue(backend.trial_cfg[family]["ignore-auto-dns"])

    def test_outcomes_by_process(self):
        import json

        from history import outcomes

        records = [
            (1, "UDPv4 link remote: [AF_INET]1.1.1.1:80"),
            (2, "UDPv4 link remote: [AF_INET]2.2.2.2:4569"),
            (1, "Initialization Sequence Completed"),
            (2, "Server poll timeout, restarting"),
        ]
        self.assertEqual(
            outcomes(json.dumps({"_PID": pid, "MESSAGE": msg}) for pid, msg in records),
            (["1.1.1.1:80"], {"2.2.2.2"}),
        )

    def test_swiss_pin(self):
        import udp

        b = udp.UDP.__new__(udp.UDP)
        b.template = Mock()
        b.template.GetSettings.return_value = {
            "vpn": {"data": {"remote-random": "yes"}}
        }
        b.cfg = {"vpn": {"data": {"remote": udp.SWISS}}}
        b.configure("CH-UK#2@" + udp.SWISS)
        data = b.trial_cfg["vpn"]["data"]
        self.assertEqual(data["remote"], udp.SWISS)
        self.assertNotIn("remote-random", data)
        with self.assertRaises(RuntimeError):
            b.configure("CH-UK#2@1.1.1.1:80")

    def test_swiss_recommendation(self):
        with redirect_stdout(StringIO()) as out:
            v["report"]({"CH-UK#2@62.169.136.229:80": [[4100, 245]] * 2}, True)
        self.assertIn("./vpn swiss --switch --hold 62.169.136.229:80", out.getvalue())

    def test_ranked_recovery(self):
        from contextlib import nullcontext

        backend = Mock()
        backend.trial.side_effect = [RuntimeError("timeout"), nullcontext()]
        with (
            patch.dict(
                v,
                active_vpns=list,
                recent=lambda: ([], set()),
                tunnel=lambda: "tun0",
                probe=lambda d: (4800, 210),
                restore=Mock(),
            ),
            patch("records.choices", return_value=["a", "b"]),
            redirect_stdout(StringIO()),
        ):
            v["recover"](backend, "dummy")
            v["restore"].assert_not_called()
        self.assertEqual(backend.trial.call_count, 2)
        backend.trial.assert_called_with("b", "dummy", keep=True)

    def test_leave_manual_vpn(self):
        backend = Mock()
        with (
            patch.dict(v, active_vpns=lambda: ["manual:vpn"]),
            redirect_stdout(StringIO()),
        ):
            v["recover"](backend, "dummy")
        backend.trial.assert_not_called()

    def test_persistent_history(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        import records

        with TemporaryDirectory() as d, patch.object(records, "STATE", Path(d)):
            records.remember(
                {"a": [[4100, 200], [4200, 190]], "b": "Setup timed out"},
                ips={"b": "192.0.2.1"},
            )
            records.remember({"c": [[1000, 300]]})
            self.assertEqual(records.failures(), {"192.0.2.1"})
            self.assertEqual(records.scores(records.leaderboard())[0][0], "a")

    def test_monitor_loss(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        import monitor

        for enabled in [False, True]:
            connect = Mock()
            with (
                TemporaryDirectory() as d,
                patch.object(monitor, "STATE", Path(d)),
                patch.object(monitor, "STATUS", Path(d) / "test.json"),
                patch("monitor.time.sleep", side_effect=[None, KeyboardInterrupt]),
                redirect_stdout(StringIO()),
                self.assertRaises(KeyboardInterrupt),
            ):
                monitor.watch(list, Mock(), Mock(), connect, enabled)
            self.assertEqual(connect.call_count, int(enabled))

    def test_cut_short_and_recover_on_restore_timeout(self):
        backend = Mock()
        backend.trial.side_effect = RuntimeError("Timeout expired")
        backend.endpoint.return_value = "192.0.2.1"
        run = Mock(
            side_effect=[v["FALLBACK"] + ":vpn", "", RuntimeError("restore timed out")]
        )
        rescue = Mock()
        with (
            patch("udp.UDP", return_value=backend),
            patch("records.remember"),
            patch.dict(v, run=run, active_vpns=list, recover=rescue, save=Mock()),
            redirect_stdout(StringIO()),
        ):
            v["sweep"](["JP#1", "JP#2", "JP#3"], 2, udp=True, saved=True)
        self.assertEqual(backend.trial.call_count, 2)
        rescue.assert_called_once()

    def test_user_reconnect_stops_switching(self):
        backend = Mock()
        backend.trial.side_effect = RuntimeError("Timeout expired")
        backend.endpoint.return_value = "192.0.2.1"
        run = Mock(side_effect=[v["FALLBACK"] + ":vpn", ""])
        with (
            patch("udp.UDP", return_value=backend),
            patch("records.remember"),
            patch.dict(v, run=run, active_vpns=lambda: ["manual:vpn"], save=Mock()),
            redirect_stdout(StringIO()),
        ):
            v["sweep"](["JP#1", "JP#2"], 2, udp=True, saved=True)
        self.assertEqual(backend.trial.call_count, 1)
        self.assertEqual(run.call_count, 2)

    def test_lock_recovers(self):
        with (
            patch("fcntl.flock", side_effect=[BlockingIOError(), None]),
            patch("time.sleep"),
        ):
            v["acquire"](Mock())
        with (
            patch("fcntl.flock", side_effect=BlockingIOError()),
            self.assertRaisesRegex(RuntimeError, "busy"),
        ):
            v["acquire"](Mock(), timeout=0)

    def test_direct_first(self):
        from argparse import Namespace

        backend = Mock()
        backend.endpoint.return_value = "212.102.51.123"
        args = Namespace(cmd="use", server="JP#448", samples=3)
        switch = Mock()
        with (
            patch("udp.UDP", return_value=backend),
            patch("preflight.uplink", return_value="eth0"),
            patch("records.log_login"),
            patch("preflight.login", side_effect=[None, (51820, 2)]),
            patch.dict(v, checked_switch=switch),
            redirect_stdout(StringIO()),
        ):
            with self.assertRaisesRegex(RuntimeError, "No switch"):
                v["precheck"](args)
            switch.assert_not_called()
            v["precheck"](args)
            self.assertEqual(switch.call_args.args[2], "JP#448@212.102.51.123:51820")

    def test_catalog_pin(self):
        import udp

        b = udp.UDP.__new__(udp.UDP)
        b.servers = {
            "JP#448": {"Servers": [{"EntryIP": "212.102.51.123", "Status": 1}]}
        }
        b.template = Mock()
        b.template.GetSettings.return_value = {"vpn": {"data": {}}}
        b.configure("JP#448@212.102.51.123:51820")
        self.assertEqual(b.trial_cfg["vpn"]["data"]["remote"], "212.102.51.123:51820")
        with self.assertRaises(RuntimeError):
            b.endpoint("JP#448@8.8.8.8:51820")

    def test_managed_switch_recovery(self):
        backend = Mock()
        backend.trial.side_effect = RuntimeError("timeout")
        active = "VPNRank-foo:vpn"
        run = Mock(side_effect=[active + ":uuid", ""])
        rescue = Mock()
        with (
            patch.dict(
                v, active_vpns=Mock(side_effect=[[active], []]), run=run, recover=rescue
            ),
            redirect_stdout(StringIO()),
            self.assertRaisesRegex(RuntimeError, "timeout"),
        ):
            v["checked_switch"](backend, "dummy", "JP#448", 3)
        self.assertEqual(run.call_args.args[-2:], ("uuid", "uuid"))
        rescue.assert_called_once_with(backend, "dummy")

    def test_checks_finish_out_of_order(self):
        from threading import Event

        from preflight import completed_logins

        first = Event()
        release = Event()

        def worker(_backend, _password, _dev, ip, _ports, *, stop):
            if ip == "slow":
                first.set()
                self.assertTrue(release.wait(3))
            else:
                self.assertTrue(first.wait(3))
            return (51820, 1)

        jobs = [(ip, ip, (51820,)) for ip in ("slow", "fast")]
        with patch("preflight.login", side_effect=worker):
            stream = completed_logins(None, "dummy", "eth0", jobs, 2)
            try:
                self.assertEqual(next(stream)[0][0], "fast")
            finally:
                release.set()
            self.assertEqual(next(stream)[0][0], "slow")
            self.assertEqual(list(stream), [])

    def test_checks_cancel_on_rejection(self):
        from preflight import completed_logins

        jobs = [("server", str(i), (51820,)) for i in range(10)]
        with patch("preflight.login", side_effect=RuntimeError("rejected")) as login:
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                list(completed_logins(None, "dummy", "eth0", jobs, 1))
            self.assertEqual(login.call_count, 1)

    def test_quick_deduplicates_addresses(self):
        from argparse import Namespace

        backend = Mock()
        backend.endpoint.return_value = "212.102.51.123"
        args = Namespace(cmd="check", servers=["JP#447", "JP#448"], jobs=4, quick=True)
        with (
            patch("udp.UDP", return_value=backend),
            patch("preflight.uplink", return_value="eth0"),
            patch("records.log_login"),
            patch("preflight.login", return_value=None) as login,
            redirect_stdout(StringIO()),
        ):
            v["precheck"](args)
            self.assertEqual(login.call_count, 1)
            self.assertEqual(login.call_args.args[-1], (51820,))

    def test_quick_history_is_port_specific(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        import records

        with TemporaryDirectory() as tmp, patch.object(records, "STATE", Path(tmp)):
            records.log_login("JP#1", "192.0.2.1", 51820, False)
            records.log_login("SG#1", "192.0.2.2", 80, True)
            self.assertEqual(records.login_history(True), ([], {"192.0.2.1"}))
            self.assertEqual(
                records.login_history(False), ([("SG#1", "192.0.2.2")], set())
            )
            with patch("records.time.time", return_value=records.time.time() + 3700):
                self.assertEqual(records.login_history(True), ([], set()))

    def test_history_respects_country_and_deduplicates(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()):
            cache = Path(tmp) / "servers.json"
            servers = [
                {
                    "Name": name,
                    "Status": 1,
                    "Tier": 2,
                    "Features": 0,
                    "City": country,
                    "EntryCountry": country,
                    "ExitCountry": country,
                    "Load": 10,
                    "Servers": [{"EntryIP": ip, "Status": 1}],
                }
                for name, country, ip in [
                    ("JP#1", "JP", "1.1.1.1"),
                    ("JP#2", "JP", "1.1.1.1"),
                    ("JP#3", "JP", "2.2.2.2"),
                    ("HK#1", "HK", "3.3.3.3"),
                ]
            ]
            cache.write_text(json.dumps({"MaxTier": 2, "LogicalServers": servers}))
            with (
                patch.dict(v, CACHE=cache),
                patch(
                    "records.login_history",
                    return_value=(
                        [("HK#1", "3.3.3.3"), ("JP#1", "1.1.1.1")],
                        {"2.2.2.2"},
                    ),
                ),
            ):
                self.assertEqual(
                    v["candidates"](3, countries={"JP"}, quick=True), ["JP#1"]
                )
