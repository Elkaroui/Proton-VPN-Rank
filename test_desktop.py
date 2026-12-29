"""Offscreen dashboard checks. Use only synthetic events and local fixtures."""

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import desktop as ui


@unittest.skipUnless(ui.Gdk.Screen.get_default(), "Requires a graphical session")
class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        rows = [
            {
                "key": f"JP#{i}@192.0.2.{i}:51820",
                "name": f"JP#{i}",
                "city": "Tokyo",
                "id": i,
                "checked": 1,
                "speed": i,
                "score": 10 - i,
                "tcp": i,
                "ok": 2,
                "total": 2,
            }
            for i in range(1, 8)
        ]
        overrides = patch.multiple(
            ui,
            STATE=root,
            SETTINGS=root / "settings",
            FAVORITES=root / "favorites",
            load_servers=lambda: rows,
            active=lambda: ("", None),
        )
        overrides.start()
        self.addCleanup(overrides.stop)
        monitor = patch.object(ui.monitor, "summary", return_value="Monitor off")
        monitor.start()
        self.addCleanup(monitor.stop)
        self.window = ui.Gtk.OffscreenWindow()
        self.panel = ui.Panel(self.window)
        self.window.show()
        self.addCleanup(self.window.destroy)
        self.wait(lambda: not self.panel.loading and not self.panel.polling)

    def wait(self, done):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            while ui.Gtk.events_pending():
                ui.Gtk.main_iteration()
            if done():
                return
            time.sleep(0.01)
        self.fail("Dashboard did not settle")

    def test_selection_and_cache(self):
        p = self.panel
        original = p.table.get_children()[0]
        p.select_top()
        self.assertEqual(p.selected, {1, 2, 3, 4, 5})
        p.sort.set_active(1)
        p.select_top()
        self.assertEqual(p.selected, {3, 4, 5, 6, 7})
        self.assertIs(p.table.get_children()[-1], original)
        p.search.set_text("JP#4")
        self.wait(lambda: p.visible == {4})
        p.select_top()
        self.assertEqual(p.selected, {4})

    def test_follow_and_filter(self):
        p = self.panel
        p.pages.set_visible_child_name("activity")
        for i in range(705):
            p.record(ui.activity.Event("success", "Login", f"server {i}"))
        pos = p.log_position
        self.wait(
            lambda: (
                pos.get_value() > 1000
                and pos.get_upper() - pos.get_page_size() - pos.get_value() < 10
            )
        )
        self.assertEqual(p.visible_events, 600)
        p.follow.set_active(False)
        pos.set_value(1000)
        p.record(ui.activity.Event("warning", "Missed", "Timed out"))
        self.wait(lambda: pos.get_value() < 1100)
        p.log_filter.set_active(2)
        self.assertEqual(p.visible_events, 1)
        p.log_search.set_text("Tokyo")
        self.assertFalse(p.visible_events)
        p.clear_activity()
        self.assertFalse(p.events)

    def test_close_and_scan(self):
        p = self.panel
        output = "CATALOG   100 distinct addresses  ·  50 to check  ·  50 skipped\nPROGRESS  50/50   2 passed   100s\n"
        proc = Mock(stdout=io.StringIO(output))
        proc.wait.return_value = 0
        with patch.object(ui.subprocess, "Popen", return_value=proc):
            p.launch(["scan"])
            self.assertTrue(p.closing())
            self.wait(lambda: not p.proc and not p.loading and not p.polling)
        self.assertFalse(p.closing())
        self.assertIn("50 of 50", p.status.get_text())
        self.assertIn("2 passed", p.status.get_text())

    def test_compact_and_comparison(self):
        p = self.panel
        self.assertFalse(p.compare_tools.get_visible())
        p.toggle_compare()
        self.assertTrue(p.compare_tools.get_visible())
        p.select_top()
        self.assertEqual(p.selected, {1, 2, 3, 4, 5})
        p.toggle_compare()
        self.assertEqual(p.selected, {1, 2, 3, 4, 5})
        self.assertFalse(p.columns[4].get_visible())
        p.favorite(p.rows[1]["key"])
        p.navigate(1)
        self.assertEqual(p.visible, {2})
        p.navigate(2)
        self.assertFalse(p.compare_mode.get_visible())
        p.navigate(0)
        self.assertEqual(len(p.visible), 7)

    def test_mini_shared_favorites_and_actions(self):
        p = self.panel
        m = p.mini = ui.Mini(p, ui.Gtk.OffscreenWindow())
        m.window.show()
        m.update()
        key = p.rows[2]["key"]
        p.favorite(key)
        m.favs.set_active(True)
        self.assertEqual(len(m.actions), 1)
        with patch.object(p, "confirm") as confirm:
            m.actions[0].clicked()
            self.assertIn(key, confirm.call_args.args[2])
            self.assertIsNone(p.proc)
        p.connection_changed(key, "test", "Monitor off", False)
        self.assertFalse(m.actions)
        self.assertEqual(m.location.get_text(), "Tokyo")
        self.assertIn("3.00", m.info.get_text())
        p.favorite(key)
        self.assertEqual(m.list.get_children(), [])
        m.favs.set_active(False)
        p.proc = Mock()
        p.busy()
        self.assertFalse(any(b.get_sensitive() for b in m.actions))
        self.assertFalse(m.disconnect.get_sensitive())
        p.proc = None

    def test_current_speed_is_bound_to_profile(self):
        p = self.panel
        p.connection_changed("Example", "uid1", "Monitor off", False)
        p.test_profile = ("Example", "uid1")
        p.job_warning = False
        p.result = ""
        p.output("current  2/2  4.22  219 ms  2341")
        self.assertEqual(p.measures[0].get_text(), "4.22")
        p.connection_changed("Example", "uid2", "Monitor off", False)
        p.output("current  2/2  8.00  219 ms  2341")
        self.assertEqual(p.measures[0].get_text(), "—")

    def test_tray_unavailable(self):
        p = self.panel
        p.hide_to_tray()
        self.assertTrue(p.window.get_visible())
        self.assertFalse(p.hide_button.get_visible())
        p.tray = Mock(connected=True)
        p.tray_changed(True)
        p.hide_to_tray()
        self.assertFalse(p.window.get_visible())
        with patch.object(p, "show_dashboard") as restore:
            p.tray_changed(False)
            restore.assert_called_once()
