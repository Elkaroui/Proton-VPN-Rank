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
            active=lambda: ("", None, None),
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

    def test_update_check_opt_in_and_cooldown(self):
        p = self.panel
        controller = p.updates
        with patch("updates.latest", return_value=Mock(number="80.1.0")) as lookup:
            controller.maybe_check()
            lookup.assert_not_called()
            p.prefs["daily_updates"] = True
            p.proc = Mock()
            controller.maybe_check()
            lookup.assert_not_called()
            p.proc = None
            controller.maybe_check()
            self.wait(lambda: controller.job is None)
            self.assertTrue(controller.badge.get_visible())
            controller.maybe_check()
            lookup.assert_called_once()
            self.assertTrue(controller.cache.is_file())

    def test_updates_need_confirmation_and_idle_vpn(self):
        p = self.panel
        controller = p.updates
        controller.target = Mock(path=Path("/tmp/fixture.AppImage"))
        controller.latest = "80.1.0"
        tabs = ui.Gtk.Notebook()
        self.addCleanup(tabs.destroy)
        controller.add_tab(tabs)
        tabs.show_all()
        self.assertTrue(controller.install.get_visible())
        p.proc = Mock()
        p.busy()
        self.assertFalse(controller.install.get_sensitive())
        controller.start(install=True)
        controller.target.install.assert_not_called()
        p.proc = None
        p.busy()
        with patch.object(ui.Gtk, "MessageDialog") as prompt:
            prompt.return_value.run.return_value = ui.Gtk.ResponseType.CANCEL
            controller.install.clicked()
            controller.target.install.assert_not_called()
            prompt.return_value.run.return_value = ui.Gtk.ResponseType.OK
            controller.install.clicked()
            self.assertTrue(p.closing())
            with patch.object(ui.subprocess, "Popen") as run:
                p.launch(["scan"])
                run.assert_not_called()
            self.wait(lambda: controller.job is None)
            controller.target.install.assert_called_once_with("80.1.0")
            self.assertIn("reopen", controller.status.get_text())
            self.assertFalse(controller.install.get_visible())
        tabs.destroy()
        self.assertIsNone(controller.page)

    def test_quick_compare_respects_visible_selection_and_priority(self):
        p = self.panel
        for row in p.rows:
            row["priority"] = (0, -row["id"], 1, 0)
        with patch.object(p, "confirm") as confirm:
            p.quick.clicked()
            title, detail, args = confirm.call_args.args
            self.assertIn("5 of 7", title)
            self.assertIn("20 MB", detail)
            self.assertEqual(
                args,
                ["speed", "--quick", "7", "6", "5", "4", "3", "--switch", "-j", "3"],
            )
            p.toggle_compare()
            p.selected = {3, 5}
            p.search.set_text("JP#3")
            self.wait(lambda: p.visible == {3})
            p.quick.clicked()
            self.assertEqual(
                confirm.call_args.args[2][:4], ["speed", "--quick", "3", "--switch"]
            )
            self.assertEqual(p.selected, {3, 5})
            p.search.set_text("JP#2")
            self.wait(lambda: p.visible == {2})
            self.assertFalse(p.quick.get_sensitive())
            p.unselect()
            self.assertTrue(p.quick.get_sensitive())
            p.navigate(2)
            self.assertFalse(p.quick.get_visible())

    def test_smart_progress_uses_login_goal(self):
        p = self.panel
        p.smart_goal = 5
        p.test_profile = None
        p.output("PROGRESS 15/800  3 passed  32s")
        self.assertAlmostEqual(p.bar.get_fraction(), 0.6)
        self.assertIn("3 of 5 logins", p.counts.get_text())
        p.output(
            "DONE  Smart scan  ·  5 passed out of 20 checked  ·  780 left for later"
        )
        self.assertEqual(p.bar.get_fraction(), 1)
        self.assertIn("780 left for later", p.result)
        p.output("BEST  JP#1  ·  4.20 Mbps  ·  Best complete run")
        self.assertIn("4.20 Mbps", p.result)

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

    def test_large_comparison_keeps_full_selection_in_scrollable_list(self):
        p = self.panel
        p.selected = set(range(1, 251))
        p.rows = [{"id": i, "name": f"US-IL#{i}"} for i in range(250, 0, -1)]
        p.prefs["samples"] = 2
        p.personal_uuid = "home"
        p.current = "Home VPN (2)"
        parent = ui.Gtk.Window()
        self.addCleanup(parent.destroy)

        def inspect(dialog):
            self.assertIn("250", dialog.props.text)
            self.assertIn("1,000 MB", dialog.props.secondary_text)
            self.assertIn("Home VPN (2)", dialog.props.secondary_text)
            self.assertNotIn("US-IL#", dialog.props.secondary_text)
            review = next(
                child
                for child in dialog.get_message_area().get_children()
                if isinstance(child, ui.Gtk.Expander)
            )
            self.assertFalse(review.get_expanded())
            scroll = review.get_child()
            self.assertIsInstance(scroll, ui.Gtk.ScrolledWindow)
            self.assertFalse(scroll.get_propagate_natural_height())
            buf = scroll.get_child().get_buffer()
            self.assertEqual(
                buf.get_text(*buf.get_bounds(), False).splitlines(),
                [f"US-IL#{i}" for i in range(1, 251)],
            )
            return ui.Gtk.ResponseType.OK

        with (
            patch.object(p, "active_window", return_value=parent),
            patch.object(ui.Gtk.MessageDialog, "run", inspect),
            patch.object(p, "launch") as launch,
        ):
            p.batch()
        args = launch.call_args.args[0]
        self.assertEqual(
            args[1 : args.index("--switch")], list(map(str, sorted(p.selected)))
        )
        self.assertEqual(args[-2:], ["--switch-from", "home"])

    def test_personal_tab_and_confirm(self):
        p = self.panel
        p.connection_changed("Home", None, "Counters", False, "home")
        with (
            patch(
                "personal.saved",
                return_value={"home": ("Home", "vpn"), "new": ("Office", "wireguard")},
            ),
            patch("personal.profiles", return_value=[]),
        ):
            p.navigate(3)
            self.wait(lambda: not p.personal.loading)
        self.assertFalse(p.quick.get_visible())
        self.assertFalse(p.personal.actions["home"].get_sensitive())
        with (
            patch.object(ui.Gtk, "MessageDialog") as d,
            patch.object(p, "launch") as launch,
        ):
            d.return_value.run.return_value = ui.Gtk.ResponseType.CANCEL
            p.personal.actions["new"].clicked()
            launch.assert_not_called()
            d.return_value.run.return_value = ui.Gtk.ResponseType.OK
            p.personal.actions["new"].clicked()
            launch.assert_called_once_with(
                ["personal", "--uuid", "new", "--switch", "--previous", "home"]
            )
        p.navigate(0)
        self.assertTrue(p.quick.get_visible())

    def test_private_qr_closes_automatically(self):
        import shutil

        import personal_ui

        if not shutil.which("qrencode"):
            self.skipTest("qrencode not installed")
        parent = ui.Gtk.Window()
        self.addCleanup(parent.destroy)

        def fast_timer(seconds, callback):
            self.assertEqual(seconds, 60)
            return ui.GLib.timeout_add(40, callback)

        with (
            patch(
                "personal.read_profile", return_value=b"[Interface]\nPrivateKey = dummy"
            ),
            patch.object(ui.GLib, "timeout_add_seconds", fast_timer),
        ):
            personal_ui.show_code(parent, Path("Phone.conf"))
        self.assertFalse(
            any(
                w.get_title() == "Private WireGuard QR"
                for w in ui.Gtk.Window.list_toplevels()
            )
        )

    def test_personal_vpn_consent(self):
        p = self.panel
        p.connection_changed("Home VPN (2)", None, "Monitor off", False, "home")
        self.assertFalse(p.disconnect_button.get_sensitive())
        self.assertFalse(p.export_current.get_visible())
        p.selected = {1}
        with (
            patch.object(ui.Gtk, "MessageDialog") as dialog,
            patch.object(p, "launch") as launch,
        ):
            prompt = dialog.return_value
            prompt.run.return_value = ui.Gtk.ResponseType.CANCEL
            p.batch()
            launch.assert_not_called()
            message = prompt.format_secondary_text.call_args.args[0]
            self.assertIn("Home VPN (2)", message)
            self.assertIn("reconnect", message)
            self.assertNotIn("stays connected", message)
            prompt.run.return_value = ui.Gtk.ResponseType.OK
            p.batch()
            args = launch.call_args.args[0]
            self.assertEqual(args[0], "speed")
            self.assertEqual(args[-2:], ["--switch-from", "home"])
            p.test_current()
            self.assertNotIn("--switch-from", launch.call_args.args[0])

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

    def test_connection_shows_keyring_state_without_revealing_login(self):
        import json

        path = ui.STATE / "setup.json"
        path.write_text(
            json.dumps({"Source": "Proton cache", "Profile": "id", "MaxTier": 2})
        )
        backend = Mock(standalone=True)
        backend.saved_password.return_value = "dummy-keyring-password"
        with (
            patch.object(ui.provision, "SETUP", path),
            patch.object(ui.provision, "keyring") as keyring,
        ):
            for state, expected in [
                ("locked", "locked"),
                ("missing", "missing"),
                ("saved", "Login saved"),
            ]:
                keyring.return_value = state
                page = ui.box(True)
                self.addCleanup(page.destroy)
                ui.setup_dialog.connection_settings(
                    page, Mock(), False, lambda: backend
                )
                status = page.get_children()[1]
                self.wait(
                    lambda expected=expected, status=status: (
                        expected in status.get_text()
                    )
                )
                keyring.assert_called_with("id", "status")
                backend.saved_password.assert_not_called()
            check = next(
                w
                for w in page.get_children()
                if isinstance(w, ui.Gtk.Button) and w.get_label() == "Check saved login"
            )
            check.clicked()
            self.wait(lambda: "available" in status.get_text())
            self.assertNotIn("dummy-keyring-password", status.get_text())
            backend.saved_password.assert_called_once()

    def test_networkmanager_login_is_separate_from_vpnrank_setup(self):
        backend = Mock(standalone=False)
        backend.saved_password.return_value = None
        page = ui.box(True)
        self.addCleanup(page.destroy)
        with patch.object(ui.provision, "SETUP", ui.STATE / "missing.json"):
            configure = ui.setup_dialog.connection_settings(
                page, Mock(), False, lambda: backend
            )
            status = page.get_children()[1]
            self.assertIn("NetworkManager", status.get_text())
            self.assertIn("separate", configure.get_label())
            backend.saved_password.assert_not_called()
            check = next(
                w
                for w in page.get_children()
                if isinstance(w, ui.Gtk.Button) and w.get_label() == "Check saved login"
            )
            check.clicked()
            self.wait(lambda: "unavailable" in status.get_text())

    def test_reopen_setup_hides_entries_and_keeps_login(self):
        parent = ui.Gtk.Window()
        self.addCleanup(parent.destroy)
        with (
            patch.object(ui.provision, "SETUP", ui.STATE / "setup.json"),
            patch.object(
                ui.provision, "keyring", return_value=("dummy-user", "dummy-password")
            ) as keyring,
            patch.object(ui.provision, "detect_profile", return_value=None),
        ):
            info = ui.provision.install(
                ("ca", "key", {"8.8.8.8": [80]}),
                "dummy-user",
                "dummy-password",
                2,
                False,
            )
            keyring.reset_mock()
            wizard = ui.setup_dialog.Wizard(parent, configured=True)
            self.addCleanup(wizard.dialog.destroy)
            self.assertEqual(wizard.pages.get_visible_child_name(), "login")
            self.assertFalse(wizard.password.get_parent().get_visible())
            self.assertFalse(wizard.password.get_text())
            self.assertFalse(wizard.user.get_text())
            self.assertEqual(wizard.plan.get_active_id(), "paid")
            self.assertFalse(wizard.online.get_active())
            wizard.change.set_active(True)
            self.assertTrue(wizard.user.get_parent().get_visible())
            wizard.password.set_text("typed")
            wizard.change.set_active(False)
            self.assertFalse(wizard.password.get_text())
            keyring.assert_not_called()
            wizard.plan.set_active_id("free")
            wizard.advance()
            self.wait(lambda: not wizard.running)
            self.assertEqual(wizard.data["MaxTier"], 0)
            keyring.assert_any_call(info["Profile"], "read")
            keyring.assert_any_call(
                wizard.data["Profile"], "store", ("dummy-user", "dummy-password")
            )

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
