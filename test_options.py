import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import ui_options


class Options(unittest.TestCase):
    def test_eta(self):
        self.assertEqual(ui_options.eta(10, 30, 45), "About 1m 30s left")
        self.assertEqual(ui_options.eta(30, 30, 45), "Complete")
        self.assertIn("Estimating", ui_options.eta(0, 30, 1))

    def test_options(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "prefs"
            path.write_text(
                json.dumps(
                    {
                        "workers": 15,
                        "mode": 1,
                        "full": True,
                        "countries": ["JP", "HK"],
                        "samples": 5,
                    }
                )
            )
            prefs = ui_options.read_settings(path)
            self.assertEqual(prefs["samples"], 5)
            self.assertEqual(
                ui_options.scan_args(prefs),
                ["scan", "-j", "3", "--country", "JP,HK", "--remaining"],
            )

    def test_hints(self):
        self.assertIn("Pause", ui_options.auth_hint("AUTH_FAILED (request limit)"))
        self.assertIn("without a recognized", ui_options.auth_hint("AUTH_FAILED"))
        self.assertFalse(ui_options.auth_hint("Server timed out"))

    def test_disconnect(self):
        fn = runpy.run_path(str(Path(__file__).with_name("vpn")))["disconnect_profile"]
        run = Mock(return_value="monitor run --recover")
        with (
            patch.dict(
                fn.__globals__, run=run, starting_connection=lambda: "JP", stage=Mock()
            ),
            patch("monitor.service") as service,
        ):
            with self.assertRaises(RuntimeError):
                fn("HK")
            run.assert_not_called()
            fn("JP")
            service.assert_called_once_with("stop", False)
            run.assert_called_with("nmcli", "connection", "down", "uuid", "JP")
