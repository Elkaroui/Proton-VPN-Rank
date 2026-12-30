"""Smart scan and quick comparison with isolated history and simulated VPNs."""

import json
import runpy
import tempfile
import time
import unittest
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import discovery
import records
import ui_options
from preflight import LoginRejected

v = runpy.run_path("vpn")["main"].__globals__


class SmartTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.backend = Mock(imported_ports=None, standalone=True)
        self.backend.servers = {
            f"JP#{i}": {
                "ExitCountry": "JP",
                "EntryCountry": "JP",
                "Servers": [{"Status": 1, "EntryIP": f"8.8.8.{i}"}],
                "City": "Tokyo",
                "Load": i,
            }
            for i in range(1, 21)
        }
        self.backend.endpoint.side_effect = lambda key: key.split("@")[1].split(":")[0]
        self.backend.trial.side_effect = lambda *a: nullcontext()
        self.login = Mock(return_value=(51820, 2))
        self.measure = Mock(return_value=[[3000, 170], [3400, 150]])
        self.run = Mock()
        for ctx in (
            patch.object(records, "STATE", self.root),
            patch("udp.UDP", return_value=self.backend),
            patch("preflight.login", self.login),
            patch("preflight.uplink", return_value="eth0"),
            patch.dict(
                v,
                STATE=self.root,
                measure=self.measure,
                run=self.run,
                starting_connection=lambda *args: None,
                active_vpns=list,
            ),
        ):
            ctx.start()
            self.addCleanup(ctx.stop)

    def cli(self, *args):
        with patch("sys.argv", ["vpn", *args]), redirect_stdout(StringIO()) as output:
            v["main"]()
        return output.getvalue()

    def test_smart_order_cache_filters_and_renamed_server(self):
        with patch("records.time.time", return_value=time.time() - 7200):
            records.log_login("JP#4", "8.8.8.4", 51820, True, 1.8)
            records.log_login("JP#6", "8.8.8.6", 51820, True, 1.1)
            records.log_login("JP#1", "8.8.8.1", 51820, False)
            records.remember(
                {
                    "JP#33@8.8.8.3:51820": [[5000, 200]] * 2,
                    "JP#5@8.8.8.5:51820": [[2500, 230]] * 2,
                }
            )
        records.log_login("JP#2", "8.8.8.2", 51820, True)
        jobs = discovery.smart_plan(discovery.catalog(self.backend, {"JP"}))
        self.assertEqual([job[0] for job in jobs[:4]], ["JP#3", "JP#5", "JP#6", "JP#4"])
        self.assertEqual(jobs[-1][0], "JP#1")
        self.assertEqual(len(jobs), 19)
        self.assertNotIn("JP#2", [j[0] for j in jobs])
        preview = self.cli("scan", "--smart", "3", "--country", "JP", "--dry-run")
        self.assertLess(preview.index("JP#3 "), preview.index("JP#5 "))
        self.backend.saved_password.assert_not_called()
        self.login.assert_not_called()

    def test_alternate_ports_and_country_spread(self):
        targets = {"8.8.8.1": "JP#1", "8.8.8.2": "JP#2", "1.1.1.1": "UK#1"}
        self.assertEqual(
            [j[0] for j in discovery.smart_plan(targets)], ["JP#1", "UK#1", "JP#2"]
        )
        with patch("records.time.time", return_value=time.time() - 7200):
            records.log_login("JP#2", "8.8.8.2", 80, True)
        jobs = discovery.smart_plan(targets, full=True)
        self.assertEqual(jobs[0], ("JP#2", "8.8.8.2", (80, 51820, 1194, 4569, 5060)))
        self.assertEqual(discovery.smart_plan(targets)[0][2], (51820,))
        imported = discovery.smart_plan(
            {"8.8.8.2": "JP#2"}, imported_ports={"8.8.8.2": [5060, 80]}
        )
        self.assertEqual(imported[0][2], (80, 5060))

    def test_stop_after_goal_and_continue_without_switching(self):
        self.login.side_effect = [None, (51820, 3), (51820, 1)]
        output = self.cli("scan", "--smart", "2", "-j", "1")
        self.assertIn("2 passed out of 3 checked", output)
        self.assertEqual(self.login.call_count, 3)
        self.assertEqual(len(discovery.history()), 3)
        self.assertEqual(len(discovery.smart_plan(discovery.catalog(self.backend))), 17)
        self.backend.trial.assert_not_called()
        self.run.assert_not_called()

    def test_parallel_early_exit_and_rejection(self):
        self.cli("scan", "--smart", "3", "-j", "3")
        self.assertLessEqual(self.login.call_count, 5)
        self.assertEqual(len(list(discovery.available(self.backend))), 3)
        self.login.side_effect = LoginRejected("AUTH_FAILED", port=51820)
        with self.assertRaises(LoginRejected):
            self.cli("scan", "--smart")
        self.run.assert_not_called()
        self.backend.trial.assert_not_called()

    def test_quick_uses_speed_then_login_time_and_distinct_ips(self):
        for i in range(1, 8):
            records.log_login(f"JP#{i}", f"8.8.8.{i}", 51820, True, 8 - i)
        records.log_login("JP#2", "8.8.8.2", 80, True, 1)
        records.remember(
            {
                "JP#2@8.8.8.2:51820": [[5000, 140]] * 2,
                "JP#3@8.8.8.3:51820": [[4000, 190]] * 2,
                "JP#7@8.8.8.7:51820": [[20000, 180], [0, 0]],
            }
        )
        records.remember(
            {"JP#1@8.8.8.1:51820": [[9000, 120]]}, stamp=time.time() - 9 * 86400
        )
        output = self.cli("speed", "--quick", "--dry-run")
        self.assertIn("5 servers", output)
        self.assertIn("20 MB", output)
        self.assertEqual(
            [s.split("@")[0] for s in output.split() if "@" in s],
            ["JP#2", "JP#3", "JP#6", "JP#5", "JP#4"],
        )
        self.backend.saved_password.assert_not_called()
        self.login.assert_not_called()

    def test_quick_does_not_replace_pending_batch_or_hold_single(self):
        path = self.root / "last.json"
        path.write_text("previous batch")
        records.log_login("JP#1", "8.8.8.1", 51820, True)
        output = self.cli("speed", "--quick", "1", "--switch")
        self.assertIn("BEST", output)
        self.assertIn("3.20 Mbps", output)
        self.measure.assert_called_once_with(2)
        self.backend.trial.assert_called_once_with(
            "JP#1@8.8.8.1:51820", self.backend.saved_password.return_value
        )
        self.assertEqual(path.read_text(), "previous batch")
        self.assertIn("3.20", self.cli("results", "--quick"))
        self.assertIn("JP#1@8.8.8.1:51820", records.leaderboard())

    def test_quick_keeps_rank_order_and_restores_personal_vpn(self):
        for i in (1, 2, 3):
            records.log_login(f"JP#{i}", f"8.8.8.{i}", 51820, True, i)

        def reverse_results(backend, password, dev, jobs, workers):
            self.assertEqual(workers, 2)
            for job in reversed(jobs):
                self.run.assert_not_called()
                yield job, None if job[0].startswith("JP#2@") else (51820, 2)

        with (
            patch("preflight.completed_logins", reverse_results),
            patch.dict(v, starting_connection=lambda uid: uid),
        ):
            output = self.cli("speed", "--quick", "--switch", "--switch-from", "home")
        self.assertIn("Login recheck failed", output)
        self.assertEqual(
            [c.args[0].split("@")[0] for c in self.backend.trial.call_args_list],
            ["JP#1", "JP#3"],
        )
        self.assertEqual(self.measure.call_count, 2)
        self.assertEqual(
            [c.args[-3:] for c in self.run.call_args_list],
            [("down", "uuid", "home"), ("up", "uuid", "home")],
        )
        self.assertEqual(discovery.priorities()["8.8.8.2:51820"][0], 3)

    def test_quick_parallel_failure_before_switch(self):
        for i in (1, 2):
            records.log_login(f"JP#{i}", f"8.8.8.{i}", 51820, True)
        self.login.side_effect = LoginRejected("AUTH_FAILED", port=51820)
        with self.assertRaises(LoginRejected):
            self.cli("speed", "--quick", "--switch")
        self.run.assert_not_called()
        self.backend.trial.assert_not_called()

    def test_saved_smart_mode(self):
        path = self.root / "prefs"
        path.write_text(
            json.dumps(
                {
                    "mode": 3,
                    "goal": 7,
                    "countries": ["JP"],
                    "outside": True,
                    "full": True,
                }
            )
        )
        self.assertEqual(
            ui_options.scan_args(ui_options.read_settings(path)),
            [
                "scan",
                "-j",
                "3",
                "--country",
                "JP",
                "--outside",
                "--full",
                "--smart",
                "7",
            ],
        )
