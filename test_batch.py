import runpy
import unittest
from contextlib import nullcontext, redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from preflight import LoginRejected

v = runpy.run_path("vpn")["batch_speed"].__globals__


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.pairs = [
            (254, "UK#454@149.40.48.106:51820"),
            (315, "UK#612@79.127.146.156:51820"),
        ]
        self.backend = Mock()
        self.backend.saved_password.return_value = "dummy"
        self.backend.trial.side_effect = lambda *a: nullcontext()
        self.backend.endpoint.side_effect = lambda key: key.split("@")[1].split(":")[0]
        self.run = Mock()
        self.measure = Mock(return_value=[[3000, 220]] * 2)
        self.login = Mock(return_value=(51820, 2.0))
        self.save = Mock()
        for ctx in (
            patch("preflight.uplink", return_value="eth0"),
            patch("preflight.login", self.login),
            patch("records.remember"),
            patch.dict(
                v,
                starting_connection=lambda switch_from=None: "original",
                active_vpns=list,
                tunnel=lambda: "tun0",
                run=self.run,
                measure=self.measure,
                save=self.save,
            ),
            redirect_stdout(StringIO()),
        ):
            ctx.__enter__()
            self.addCleanup(ctx.__exit__, None, None, None)

    def test_select(self):
        available = [(n, s, 1) for n, s in self.pairs]
        self.assertEqual(
            v["select_results"](available, [315, 254, 315], False), self.pairs[::-1]
        )
        self.assertEqual(v["select_results"](available, [], True), self.pairs)
        for ids, all_results in [([254, 999], False), ([315], True), ([], False)]:
            with self.assertRaises(RuntimeError):
                v["select_results"](available, ids, all_results)

    def test_batch(self):
        v["batch_speed"](self.backend, self.pairs, 2)
        self.run.assert_called_once_with(
            "nmcli", "connection", "down", "uuid", "original"
        )
        self.assertEqual(self.measure.call_count, 2)
        self.assertEqual(self.save.call_count, 2)
        self.backend.activate.assert_called_once_with("original", "dummy")

    def test_auth_rejection(self):
        self.login.side_effect = [(51820, 2), LoginRejected("denied")]
        with self.assertRaises(LoginRejected):
            v["batch_speed"](self.backend, self.pairs, 2)
        self.run.assert_not_called()
        self.backend.trial.assert_not_called()

    def test_no_candidates(self):
        self.login.return_value = None
        v["batch_speed"](self.backend, self.pairs, 2)
        self.run.assert_not_called()

    def test_cancel(self):
        self.measure.side_effect = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            v["batch_speed"](self.backend, self.pairs, 2)
        self.backend.activate.assert_called_once_with("original", "dummy")

    def test_resume_legacy(self):
        saved = {"mode": "udp", "rows": {self.pairs[0][1]: [[5100, 180], [5700, 181]]}}
        pending, samples, rows = v["resume_plan"](
            saved, [(i, name, 1) for i, name in self.pairs]
        )
        self.assertEqual(pending, self.pairs[1:])
        self.assertEqual(samples, 2)
        v["batch_speed"](self.backend, pending, samples, rows)
        self.assertEqual(self.measure.call_count, 1)
        self.assertEqual(len(self.save.call_args.args[0]), 2)
        self.assertEqual(
            self.save.call_args.args[0][self.pairs[0][1]],
            saved["rows"][self.pairs[0][1]],
        )

    def test_resume_skips_failed_and_preserves_subset(self):
        data = {
            "mode": "udp",
            "batch": {"targets": self.pairs, "samples": 4},
            "rows": {self.pairs[0][1]: "Connection failed"},
        }
        pending, n, _ = v["resume_plan"](data, [(777, "other", 1)])
        self.assertEqual(pending, self.pairs[1:])
        self.assertEqual(n, 4)
