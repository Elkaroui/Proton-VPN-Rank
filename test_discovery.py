import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import discovery
import records
from udp import UDP


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = patch.object(records, "STATE", Path(tmp.name))
        state.start()
        self.addCleanup(state.stop)
        self.backend = UDP.__new__(UDP)

        def server(country, load, *ips):
            return {
                "EntryCountry": country,
                "ExitCountry": country,
                "Load": load,
                "Servers": [{"Status": 1, "EntryIP": ip} for ip in ips],
            }

        self.backend.servers = {
            "JP#1": server("JP", 20, "1.1.1.1", "8.8.8.8"),
            "JP#2": server("JP", 10, "1.1.1.1"),
            "CH#1": server("CH", 12, "9.9.9.9"),
        }

    def test_all_nodes_and_aliases(self):
        self.assertEqual(
            discovery.catalog(self.backend, outside=True),
            {"1.1.1.1": "JP#2", "8.8.8.8": "JP#1"},
        )
        self.assertEqual(discovery.catalog(self.backend, {"CH"}), {"9.9.9.9": "CH#1"})
        self.assertEqual(self.backend.endpoint("JP#1@8.8.8.8:51820"), "8.8.8.8")

    def test_selection_and_resume(self):
        targets = discovery.catalog(self.backend)
        number = records.log_login("JP#1", "8.8.8.8", 51820, True)
        records.log_login("JP#2", "1.1.1.1", 51820, False)
        self.assertEqual(discovery.plan(targets), [("CH#1", "9.9.9.9", (51820,))])
        self.assertEqual(len(discovery.plan(targets, fresh=True)), 3)
        self.assertEqual(len(discovery.plan(targets, full=True)), 2)
        hit = next(discovery.available(self.backend))
        self.assertEqual(hit[:2], (number, "JP#1@8.8.8.8:51820"))
        records.log_login("JP#1", "8.8.8.8", 51820, False)
        self.assertEqual(list(discovery.available(self.backend)), [])
        self.assertEqual(records.log_login("JP#1", "8.8.8.8", 51820, True), number)

    def test_expired_results(self):
        with patch("records.time.time", return_value=1000):
            records.log_login("JP#2", "1.1.1.1", 51820, True)
        self.assertEqual(list(discovery.available(self.backend)), [])

    def test_remaining_ignores_age_but_checks_port(self):
        with patch("records.time.time", return_value=1000):
            records.log_login("JP#1", "8.8.8.8", 51820, False)
            records.log_login("JP#2", "1.1.1.1", 80, True)
        targets = discovery.catalog(self.backend, {"JP"})
        self.assertEqual(len(discovery.plan(targets)), 2)
        self.assertEqual(
            discovery.plan(targets, remaining=True), [("JP#2", "1.1.1.1", (51820,))]
        )

    def test_rejected_scan_keeps_progress(self):
        from argparse import Namespace
        from unittest.mock import Mock

        from preflight import LoginRejected, rejection_reason

        def stream(*args):
            yield (("JP#2", "1.1.1.1", (51820,)), (51820, 2))
            raise LoginRejected("AUTH_FAILED", name="JP#1", ip="8.8.8.8", port=51820)

        stage = Mock()
        args = Namespace(
            country=None,
            outside=False,
            fresh=False,
            full=False,
            remaining=False,
            dry_run=False,
            jobs=2,
        )
        with (
            patch("discovery.completed_logins", stream),
            patch("discovery.uplink", return_value="eth0"),
            patch.object(self.backend, "saved_password", return_value="dummy"),
            self.assertRaises(LoginRejected),
        ):
            discovery.scan(self.backend, args, stage)
        self.assertIn("2/3 checked", stage.call_args.args[1])
        self.assertEqual(len(discovery.history()), 2)
        self.assertEqual(
            discovery.plan(discovery.catalog(self.backend), remaining=True),
            [("CH#1", "9.9.9.9", (51820,))],
        )
        self.assertEqual(rejection_reason("AUTH_FAILED,private data"), "reason unknown")
        self.assertEqual(
            rejection_reason("AUTH_FAILED,Too many connections"), "connection limit"
        )

    def test_login_source_reported_only_when_used(self):
        from argparse import Namespace
        from unittest.mock import Mock

        args = Namespace(
            country=None,
            outside=False,
            fresh=False,
            full=False,
            remaining=False,
            dry_run=False,
            jobs=1,
        )
        stage = Mock()
        with (
            patch("discovery.uplink", return_value="eth0"),
            patch.object(
                self.backend, "saved_password", return_value="dummy-secret"
            ) as saved,
            patch("discovery.show"),
            patch("discovery.plan", return_value=[]) as plan,
            patch(
                "discovery.completed_logins", side_effect=lambda *args: (x for x in ())
            ),
        ):
            discovery.scan(self.backend, args, stage)
            saved.assert_not_called()
            self.assertIn("No new OpenVPN login", stage.call_args.args[1])
            plan.return_value = [("JP#1", "8.8.8.8", (51820,))]
            for standalone, source in [
                (False, "NetworkManager"),
                (True, "desktop keyring"),
            ]:
                stage.reset_mock()
                self.backend.standalone = standalone
                discovery.scan(self.backend, args, stage)
                self.assertIn(source, str(stage.call_args_list))
                self.assertNotIn("dummy-secret", str(stage.call_args_list))
