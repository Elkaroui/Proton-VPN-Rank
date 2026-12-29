import unittest

import activity


class ActivityTests(unittest.TestCase):
    def test_no_duplicate_counters_or_terminal_table(self):
        for line in [
            "PROGRESS 10/100  4 passed  18s",
            "Server               OK       Median Mbps   Worst TCP   Score",
            "123   NL#12          Amsterdam     192.0.2.12:51820      5 min",
            "Use winner: ./vpn use --switch 'NL#12@192.0.2.12:51820'",
        ]:
            self.assertIsNone(activity.event(line))

    def test_diagnostics(self):
        for line in [
            "CH#1 AUTH_FAILED (reason unknown). Checks stopped.",
            "MISSED     curl: operation timed out",
            "Server list is unavailable",
            "NO LOGIN   1/1  JP#12",
            "STOP       Two consecutive failures. Ending batch.",
        ]:
            self.assertEqual(activity.event(line).kind, "warning")

    def test_actions(self):
        event = activity.event("DIRECT  eth0  ·  3 parallel  ·  Ctrl+C keeps results")
        self.assertEqual(
            event.message, "eth0  ·  3 parallel  ·  Stop keeps completed checks"
        )
        self.assertIn(
            "Resume tests",
            activity.event(
                "PENDING   8 untested. Continue with ./vpn speed --resume --switch"
            ).message,
        )
        self.assertEqual(
            activity.event("PASS   2/30   ID 12   DE#1  login 1.2s").kind, "success"
        )

    def test_results(self):
        event = activity.event("JP#1@192.0.2.1:51820  2/2  4.62   330 ms  2000")
        self.assertEqual(event.kind, "success")
        self.assertIn("JP#1", event.message)
        self.assertIn("4.62 Mbps", event.message)
        self.assertEqual(activity.event("current 1/2 1.67 230 ms 600").kind, "warning")
        self.assertEqual(
            activity.event("1 / 3  3.22 Mbps   ·   TCP 30 ms").title, "Sample"
        )
