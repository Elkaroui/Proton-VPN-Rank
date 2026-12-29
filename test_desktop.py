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
    @classmethod
    def setUpClass(cls):
        ui.theme()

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

    def test_activity_uses_dashboard_font_and_aligned_columns(self):
        p = self.panel
        p.pages.set_visible_child_name("activity")
        log_font = p.log.get_pango_context().get_font_description()
        search_font = p.log_search.get_pango_context().get_font_description()
        self.assertEqual(log_font.get_family(), search_font.get_family())
        self.assertEqual(log_font.get_size(), search_font.get_size())
        for title in ("Login", "Connected"):
            p.record(ui.activity.Event("success", title, "Chicago"))
        buf = p.log.get_buffer()
        rows = buf.get_text(*buf.get_bounds(), False).splitlines()
        positions = []
        for index, row in enumerate(rows):
            start = buf.get_iter_at_line_offset(index, row.index("Chicago"))
            positions.append(p.log.get_iter_location(start).x)
        self.assertEqual(len(positions), 2)
        self.assertEqual(positions[0], positions[1])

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

    def test_setup_skips_file_only_when_detected(self):
        parent = ui.Gtk.Window()
        self.addCleanup(parent.destroy)
        profile = ("ca", "key", {})
        with patch.object(ui.provision, "detect_profile", return_value=profile):
            wizard = ui.setup_dialog.Wizard(parent)
        self.addCleanup(wizard.dialog.destroy)
        self.assertEqual(wizard.pages.get_visible_child_name(), "login")
        self.assertEqual(wizard.plan.get_active_id(), "auto")
        self.assertFalse(wizard.password.get_visibility())
        wizard.go_back()
        self.assertEqual(wizard.pages.get_visible_child_name(), "file")
        wizard.go_back()
        self.assertEqual(wizard.pages.get_visible_child_name(), "login")
        self.assertIs(wizard.profile, profile)
        with patch.object(ui.provision, "detect_profile", return_value=None):
            manual = ui.setup_dialog.Wizard(parent)
        self.addCleanup(manual.dialog.destroy)
        self.assertEqual(manual.pages.get_visible_child_name(), "file")
        self.assertFalse(manual.back.get_visible())
        manual.show_login(("ca", "key", {"8.8.8.8": [80]}))
        self.assertEqual(manual.plan.get_active_id(), "free")
        self.assertFalse(manual.plan.set_active_id("auto"))

    def test_first_launch_offers_setup_once_and_allows_retry(self):
        p = self.panel
        with (
            patch("desktop.setup_dialog.Wizard") as wizard,
            patch.object(p, "launch") as launch,
        ):
            wizard.return_value.run.return_value = None
            for _ in range(2):
                p.loaded([], 0, ui.provision.SetupRequired("Missing profile"))
            wizard.assert_called_once()
            self.assertTrue(p.needs_setup)
            self.assertEqual(p.scanbutton.get_label(), "Set up VPNRank")
            p.scanbutton.clicked()
            self.assertEqual(wizard.call_count, 2)
            launch.assert_not_called()

    def test_setup_finishes_without_connecting(self):
        p = self.panel
        with (
            patch("desktop.setup_dialog.Wizard") as wizard,
            patch.object(p, "launch") as launch,
        ):
            wizard.return_value.run.return_value = {"Source": "Imported profile"}
            p.loaded([], 0, ui.provision.SetupRequired("Missing profile"))
            self.wait(lambda: not p.loading)
            self.assertFalse(p.needs_setup)
            self.assertIn("Find servers", p.scanbutton.get_label())
            launch.assert_not_called()
