"""VPNRank desktop launcher. Connection operations stay in the existing CLI."""

import json
import os
import re
import signal
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

import dbus
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango

import activity
import discovery
import export_dialog
import monitor
import personal as private_vpns
import personal_ui
import provision
import records
import setup_dialog
import ui_options
from desktop_views import (
    Mini,
    add,
    add_location,
    add_star,
    box,
    button,
    dropdown,
    icon_button,
    label,
    logo,
    matches,
    sort_key,
    styled,
    tray_for,
)
from udp import UDP
from update_ui import UpdateController

ROOT = Path(__file__).resolve().parent
STATE = records.STATE
SETTINGS = STATE / "preferences.json"
FAVORITES = STATE / "favorites.json"
CACHE = provision.PROTON_CACHE
TEMPLATE = "ch-uk-02.protonvpn.udp"


def load_servers():
    if not provision.SETUP.is_file() and not CACHE.is_file():
        raise provision.SetupRequired("OpenVPN setup required.")
    backend = UDP(TEMPLATE, CACHE)
    ids = {key: num for num, key, _ in discovery.available(backend)}
    checked = {
        f"{ip}:{port}": max(passed, missed)
        for _, _, ip, port, passed, missed in discovery.history()
    }
    with records.database() as db:
        measured = dict(db.execute("SELECT name,max(stamp) FROM runs GROUP BY name"))
    history = records.leaderboard()
    scored = dict(records.scores(history))
    ranks = discovery.priorities()
    rows = []
    for key in dict.fromkeys([*scored, *ids]):
        if "@" not in key:
            continue
        try:
            backend.endpoint(key)
        except (ValueError, RuntimeError):
            continue
        name, pair = key.split("@")
        city = backend.servers.get(name, {}).get("City") or (
            "London via Switzerland" if name == "CH-UK#2" else name
        )
        samples = history.get(key, [])
        ok = [(r, t) for r, t in samples if r]
        median = statistics.median(r for r, t in ok) / 1000 if ok else 0
        worst = max((t for r, t in ok), default=0)
        rows.append(
            {
                "checked": max(checked.get(pair, 0), measured.get(key, 0)),
                "key": key,
                "name": name,
                "city": city,
                "pair": pair,
                "priority": ranks.get(pair, discovery.UNKNOWN),
                "id": ids.get(key),
                "score": scored.get(key, 0),
                "speed": median,
                "tcp": worst,
                "ok": len(ok),
                "total": len(samples),
            }
        )
    return rows


def active():
    names = subprocess.check_output(
        ["nmcli", "-g", "NAME,TYPE,UUID", "connection", "show", "--active"],
        text=True,
        timeout=4,
    )
    external_tunnel = ""
    for raw in names.splitlines():
        line, uid = raw.rsplit(":", 1)
        name, kind = line.rsplit(":", 1)
        name = name.replace(r"\:", ":")
        if kind == "tun":
            external_tunnel = name
        if kind == "vpn":
            if name.startswith("VPNRank-"):
                return name[8:].rsplit("-", 1)[0], uid, None
            if name == TEMPLATE and not provision.SETUP.is_file():
                return "CH-UK#2", uid, None
        if kind in ("vpn", "wireguard"):
            # Keep personal profiles out of Disconnect and Export.
            return name, None, uid
    return external_tunnel, None, None


class Panel:
    template = TEMPLATE

    def __init__(self, window):
        self.window = window
        window.set_title("VPNRank")
        window.set_icon_from_file(str(ROOT / "vpnrank.svg"))
        window.set_default_size(960, 760)
        window.connect("delete-event", self.closing)
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.prefs = ui_options.read_settings(SETTINGS)
        self.uuid = None
        self.personal_uuid = None
        self.favs = (
            set(json.loads(FAVORITES.read_text())) if FAVORITES.exists() else set()
        )
        self.selected = set()
        self.rows = []
        self.proc = None
        self.current = ""
        self.cancelled = False
        self.loading = self.refresh_again = self.polling = False
        self.closed = False
        self.needs_setup = False
        self.offered_setup = False
        self.updating_catalog = False
        self.wizard = None
        window.connect("destroy", self.destroyed)
        self.events = deque(maxlen=600)
        self.row_cache = {}
        self.mini = None
        self.tray = None
        self.comparing = False
        self.favorites_only = False
        self.countries = ui_options.country_names()
        self.failure = False
        self.detail = ""
        self.latest_test = None
        main = styled(box(True, 12), "shell")
        main.set_border_width(20)
        window.add(main)
        top = add(main, box(False, 8))
        add(top, logo(31))
        add(top, label("VPNRank", "brand"), True)
        self.updates = UpdateController(self, top, STATE / "update-check.json")
        self.refresh = add(
            top, icon_button("view-refresh-symbolic", "Refresh", self.refresh_catalog)
        )
        self.settings = add(
            top,
            icon_button(
                "emblem-system-symbolic", "Settings", lambda: self.preferences(True)
            ),
        )
        self.hide_button = add(
            top, icon_button("go-down-symbolic", "Hide to tray", self.hide_to_tray)
        )
        self.hide_button.set_no_show_all(True)
        add(top, button("Mini mode", self.show_mini))
        self.scanbutton = add(
            top, button("＋  Find servers", self.preferences, "accent")
        )

        card = add(main, styled(box(False, 22), "hero"))
        identity = add(card, box(True, 3), True)
        self.state_label = add(identity, label("CHECKING", "caption"))
        self.location = add(identity, label("Checking VPN…", "location"))
        self.profile = add(identity, label("", "small"))
        self.measures = []
        for text, unit in [("MEDIAN", "Mbps"), ("WORST TCP", "ms")]:
            col = add(card, box(True, 6))
            col.set_valign(Gtk.Align.CENTER)
            add(col, label(text, "caption"))
            numbers = add(col, box(False, 5))
            self.measures.append(add(numbers, label("—", "metric")))
            add(numbers, label(unit, "small"))
        self.test = add(card, button("Test speed", self.test_current))
        self.export_current = add(
            card, button("Export", lambda: self.export(self.current))
        )
        self.export_current.set_valign(Gtk.Align.CENTER)
        self.export_current.set_tooltip_text("Save .ovpn or send to phone")

        self.disconnect_button = add(
            card,
            icon_button(
                "system-shutdown-symbolic", "Disconnect", self.disconnect, "danger"
            ),
        )
        self.test.set_valign(Gtk.Align.CENTER)
        self.disconnect_button.set_valign(Gtk.Align.CENTER)
        nav = add(main, styled(box(False, 14), "tabs"))
        self.pages = Gtk.Stack()
        self.pages.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.pages.set_transition_duration(120)
        self.tabs = []
        for index, title in enumerate(("Servers", "Favorites", "Activity", "Personal")):
            self.tabs.append(
                add(nav, button(title, lambda n=index: self.navigate(n), "tab"))
            )
        self.idle_info = add(nav, label("", "small"), True)
        self.idle_info.set_xalign(1)
        self.progress = add(nav, box(True, 5), True)
        self.progress.set_no_show_all(True)
        self.counts = add(self.progress, label("", "small"))
        self.bar = add(self.progress, Gtk.ProgressBar())
        self.counts.show()
        self.bar.show()
        add(main, self.pages, True)
        servers = box(True, 7)
        self.pages.add_titled(servers, "servers", "Servers")
        tools = add(servers, box())
        self.search = add(tools, Gtk.SearchEntry(), True)
        self.search.set_placeholder_text("Search city, country, server, ID or IP")
        self.filter = add(
            tools, dropdown(["All results", "Recent logins", "Untested", "Measured"])
        )
        self.sort = add(
            tools, dropdown(["Best score", "Fastest download", "Lowest TCP"])
        )
        self.search.connect("search-changed", lambda *_: self.render())
        for combo in (self.filter, self.sort):
            combo.connect("changed", lambda *_: self.render())
        self.compare_tools = add(servers, box(False, 8))
        self.top_five = add(self.compare_tools, button("Select top 5", self.select_top))
        self.top_five.set_tooltip_text(
            "Replace selection with the first five eligible servers in this view"
        )
        self.clear = add(self.compare_tools, button("Clear selection", self.unselect))
        self.selected_info = add(self.compare_tools, label("", "small"), True)
        self.compare = add(
            self.compare_tools, button("Test selected", self.batch, "accent")
        )
        self.widths = [0, 98, 80, 66, 55, 104, 32, 34, 104]
        self.head = add(servers, styled(box(False, 10), "head"))
        self.all = add(self.head, Gtk.CheckButton())
        self.all.set_tooltip_text("Select all visible servers with a recent login")
        self.all.connect("clicked", self.toggle_all)
        self.columns = []
        for text, width in zip(
            [
                "Location",
                "Mbps",
                "TCP max",
                "Passed",
                "Score",
                "Last check",
                "",
                "",
                "",
            ],
            self.widths,
        ):
            self.columns.append(add(self.head, label(text, "small", width), not width))
        scroll = add(servers, Gtk.ScrolledWindow(), True)
        scroll.set_min_content_height(235)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.table = Gtk.ListBox()
        self.table.set_selection_mode(Gtk.SelectionMode.NONE)
        scroll.add(self.table)
        placeholder = label("No matches. Change the filters or find servers.", "muted")
        self.table.set_placeholder(placeholder)
        placeholder.show()
        self.table.set_sort_func(lambda a, b: a.order - b.order)
        self.make_activity()
        self.personal = personal_ui.PersonalPage(self)
        self.pages.add_titled(self.personal.widget, "personal", "Personal")
        foot = add(main, styled(box(), "footer"))
        self.status = add(foot, label("Ready", "small"), True)
        self.status.connect(
            "notify::label", lambda w, *_: w.set_tooltip_text(w.get_text())
        )
        self.resume = add(
            foot,
            button(
                "Resume tests",
                lambda: self.confirm(
                    "Resume unfinished comparison?",
                    "Test the outstanding servers and keep the previous results.",
                    ["speed", "--resume", "--switch"],
                ),
            ),
        )
        self.resume.set_no_show_all(True)
        self.pending = 0
        self.quick = add(foot, button("Quick compare", self.quick_compare))
        self.quick.set_tooltip_text(
            "Test up to five promising servers in this view, using visible selections if checked. Two downloads each."
        )
        self.compare_mode = add(foot, button("Compare servers", self.toggle_compare))
        self.stop = add(foot, button("Stop", self.cancel, "danger"))
        self.connects = []
        self.visible = set()
        self.pages.connect("notify::visible-child", self.update_tabs)
        self.timer = GLib.timeout_add_seconds(6, self.poll)
        main.show_all()
        self.update_tabs()
        self.compare_layout()
        self.reload()
        self.poll()
        self.busy()

    def test_current(self):
        self.launch(["current", "--samples", str(self.prefs["single"])])

    def navigate(self, index):
        if index == 3:
            self.pages.set_visible_child_name("personal")
            self.personal.load()
        elif index != 2:
            self.favorites_only = index == 1
            self.pages.set_visible_child_name("servers")
            self.render()
        else:
            self.pages.set_visible_child_name("activity")
        self.update_tabs()

    def update_tabs(self, *_):
        page = self.pages.get_visible_child_name()
        logs = page != "servers"
        active_tab = {"personal": 3, "activity": 2}.get(page, int(self.favorites_only))
        for number, tab in enumerate(self.tabs):
            context = tab.get_style_context()
            (context.add_class if number == active_tab else context.remove_class)(
                "selected"
            )
        self.compare_mode.set_visible(not logs)
        self.quick.set_visible(not logs)
        self.tabs[0].set_label(f"Servers   {len(self.rows)}")
        self.tabs[1].set_label(
            f"Favorites   {sum(r['key'] in self.favs for r in self.rows)}"
        )

    def toggle_compare(self):
        self.comparing = not self.comparing
        self.compare_layout()
        self.render()

    def compare_layout(self):
        for widget in (self.compare_tools, self.all, self.columns[4], self.columns[5]):
            widget.set_visible(self.comparing)
        self.compare_mode.set_label("Done" if self.comparing else "Compare servers")

    def active_window(self):
        return (
            self.mini.window
            if self.mini and self.mini.window.is_visible()
            else self.window
        )

    def show_mini(self):
        if not self.mini:
            self.mini = Mini(self)
        self.window.hide()
        self.mini.show()

    def show_dashboard(self):
        if self.mini:
            self.mini.window.hide()
        self.window.present()

    def tray_changed(self, ready):
        self.hide_button.set_visible(ready)
        if self.mini:
            self.mini.hide_button.set_visible(ready)
        if not ready and not self.closed and not self.active_window().is_visible():
            self.show_dashboard()

    def hide_to_tray(self):
        if self.tray and self.tray.connected:
            self.active_window().hide()

    def destroyed(self, *_):
        self.closed = True
        if self.tray:
            self.tray.close()
        if self.mini:
            self.mini.window.destroy()
        GLib.source_remove(self.timer)

    def poll(self):
        self.updates.maybe_check()
        if not self.polling:
            self.polling = True
            threading.Thread(target=self.read_connection, daemon=True).start()
        return True

    def read_connection(self):
        try:
            current, uid, personal = active()
            detail = private_vpns.tunnel_stats() if personal else monitor.summary()
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            GLib.idle_add(self.connection_changed, "", None, str(exc), True)
        else:
            GLib.idle_add(
                self.connection_changed, current, uid, detail, False, personal
            )

    def connection_changed(self, current, uid, detail, failed, personal=None):
        self.polling = False
        if self.closed:
            return
        if (
            uid != self.uuid
            or personal != self.personal_uuid
            or current != self.current
        ):
            self.latest_test = None
        self.uuid = uid
        self.personal_uuid = personal
        self.failure = failed
        self.detail = detail
        if current != self.current:
            self.current = current
            self.render()
        self.update_connection()
        self.busy()

    def update_connection(self):
        current = self.current
        row = next((r for r in self.rows if r["key"] == current), None)
        city = row["city"] if row else current.split("@")[0]
        if self.uuid and current == "CH-UK#2":
            city = "London via Switzerland"
        self.state_label.set_text(
            "●  CONNECTED"
            if current
            else "STATUS UNKNOWN"
            if self.failure
            else "DISCONNECTED"
        )
        context = self.state_label.get_style_context()
        (context.add_class if current else context.remove_class)("green")
        self.location.set_text(
            city or ("Status unavailable" if self.failure else "No active VPN")
        )
        self.location.set_tooltip_text(current or self.detail)
        self.profile.set_text(
            (
                current.split("@")[0] + "   ·   OpenVPN UDP"
                if self.uuid
                else ("Personal VPN · " + self.detail)
                if self.personal_uuid
                else "External tunnel"
            )
            if current
            else self.detail
            if self.failure
            else "Choose a server to connect"
        )
        self.profile.set_tooltip_text(self.detail)
        speed, tcp = self.latest_test or ((row["speed"], row["tcp"]) if row else (0, 0))
        for field, value in zip(
            self.measures, (f"{speed:.2f}" if speed else "—", str(tcp or "—"))
        ):
            field.set_text(value)
            field.set_tooltip_text(
                "Latest speed test"
                if self.latest_test
                else "Saved measurements for this endpoint"
            )
        self.idle_info.set_text(
            "Closing VPNRank leaves your VPN connected" if current else ""
        )
        if self.mini and self.mini.window.get_visible():
            self.mini.update()
        if self.tray:
            self.tray.update(self.location.get_text())

    def setup(self):
        if self.proc or self.updating_catalog or self.wizard:
            return
        self.offered_setup = True
        self.wizard = setup_dialog.Wizard(
            self.active_window(), configured=not self.needs_setup
        )
        try:
            data = self.wizard.run()
        finally:
            self.wizard = None
        if data and not self.closed:
            self.needs_setup = False
            self.scanbutton.set_label("＋  Find servers")
            self.status.set_text(
                "OpenVPN setup saved. Click Find servers to check your login."
            )
            self.reload()

    def refresh_catalog(self):
        if self.updating_catalog or self.proc:
            return
        self.record(
            activity.Event(
                "info",
                "Catalog",
                "Refreshing the server list. No OpenVPN login needed.",
            )
        )
        if not provision.SETUP.is_file():
            self.reload()
            return
        self.updating_catalog = True
        self.busy()
        self.status.set_text("Refreshing server list…")

        def worker():
            try:
                data = provision.refresh()
                message = (
                    f"{data['Source']}   ·   {len(data['LogicalServers'])} entries"
                )
                kind = "info"
            except (OSError, RuntimeError, KeyError, ValueError) as exc:
                message = f"{exc} Keeping the saved list."
                kind = "warning"
            GLib.idle_add(self.refreshed, message, kind)

        threading.Thread(target=worker, daemon=True).start()

    def refreshed(self, message, kind):
        self.updating_catalog = False
        if not self.closed:
            self.record(activity.Event(kind, "Catalog", message))
            self.status.set_text(message)
            self.reload()
            self.busy()

    def reload(self):
        if self.loading:
            self.refresh_again = True
            return
        self.loading = True
        self.refresh.set_sensitive(False)
        threading.Thread(target=self.read_servers, daemon=True).start()

    def read_servers(self):
        try:
            rows = load_servers()
            last = STATE / "last.json"
            saved = json.loads(last.read_text()) if last.exists() else {}
            targets = (saved.get("batch") or {}).get("targets", [])
            pending = sum(name not in saved.get("rows", {}) for _, name in targets)
        except (
            RuntimeError,
            ValueError,
            KeyError,
            OSError,
            subprocess.SubprocessError,
            sqlite3.Error,
            dbus.DBusException,
        ) as exc:
            GLib.idle_add(self.loaded, [], 0, exc)
        else:
            GLib.idle_add(self.loaded, rows, pending, None)

    def loaded(self, rows, pending, error):
        self.loading = False
        if self.closed:
            return
        self.refresh.set_sensitive(not self.proc and not self.updating_catalog)
        if self.refresh_again:
            self.refresh_again = False
            self.reload()
        self.needs_setup = isinstance(error, provision.SetupRequired)
        self.scanbutton.set_label(
            "Set up VPNRank" if self.needs_setup else "＋  Find servers"
        )
        if self.needs_setup:
            self.status.set_text(
                "Set up OpenVPN to find servers. No connection required."
            )
            if not self.offered_setup:
                self.setup()
            return
        if error:
            self.record(activity.Event("warning", "Refresh", str(error)))
            self.status.set_text(f"Cannot load results. {error}")
            return
        self.rows = rows
        self.pending = pending
        self.resume.set_visible(bool(pending))
        self.resume.set_label(f"Resume tests ({pending})")
        self.selected.intersection_update(r["id"] for r in self.rows if r["id"])
        best = next(
            (r for r in self.rows if r["score"] and r["ok"] == r["total"]), None
        )

        self.update_connection()
        self.update_tabs()
        self.render()
        if not self.proc and self.status.get_text().startswith(
            (
                "Ready",
                "Cannot load results.",
                "Best score",
                "Find servers to get started",
                "Compare servers to measure speed",
            )
        ):
            self.status.set_text(
                f"Best score   ·   {best['city']}   ·   {best['speed']:.2f} Mbps   ·   {best['tcp']} ms"
                if best
                else "Find servers to get started"
                if not rows
                else "Compare servers to measure speed"
            )

    def render(self):
        q = self.search.get_text().casefold().strip()
        mode = self.filter.get_active()

        def include(r):
            return (
                matches(r, q, self.countries)
                and (not self.favorites_only or r["key"] in self.favs)
                and [True, r["id"], not r["speed"], r["speed"]][mode]
            )

        maximum = max((r["speed"] for r in self.rows), default=0)
        visible = list(filter(include, self.rows))
        visible.sort(key=sort_key(self.sort.get_active()))
        self.visible = {r["id"] for r in visible if r["id"]}
        self.ordered_ids = [r["id"] for r in visible if r["id"]]
        self.connects = []
        keys = {r["key"] for r in self.rows}
        for key in self.row_cache.keys() - keys:
            self.row_cache.pop(key)[0].destroy()
        shown = {r["key"] for r in visible}
        for key in self.row_cache.keys() - shown:
            self.row_cache[key][0].hide()
        self.syncing = True
        for index, row in enumerate(visible):
            key = row["key"]
            current = key == self.current
            signature = (row, current, key in self.favs, self.comparing, maximum)
            cached = self.row_cache.get(key)
            if cached and cached[1] == signature:
                widget, _, check, b = cached
                widget.order = index
                check.set_active(row["id"] in self.selected)
                widget.show()
                if not current:
                    self.connects.append(b)
                continue
            if cached:
                cached[0].destroy()
            widget = Gtk.ListBoxRow()
            widget.order = index
            self.table.add(widget)
            line = box(False, 10)
            widget.add(line)
            check = Gtk.CheckButton()
            if self.comparing:
                add(line, check)
                check.set_sensitive(bool(row["id"]))
                check.set_active(row["id"] in self.selected)
                check.connect("toggled", self.toggle, row["id"])
            add_location(line, row, self.comparing)
            rate = add(line, box(True, 4))
            rate.set_size_request(self.widths[1], -1)
            rate.set_valign(Gtk.Align.CENTER)
            add(rate, label(f"{row['speed']:.2f}" if row["speed"] else "—", "city"))
            if row["speed"]:
                meter = add(rate, styled(Gtk.ProgressBar(), "speed"))
                meter.set_fraction(row["speed"] / maximum)
                meter.set_halign(Gtk.Align.START)
                meter.set_size_request(74, -1)
            add(
                line,
                label(f"{row['tcp']} ms" if row["tcp"] else "—", "", self.widths[2]),
            )
            add(
                line,
                label(
                    f"{row['ok']}/{row['total']}" if row["total"] else "—",
                    "partial" if row["ok"] < row["total"] else "",
                    self.widths[3],
                ),
            )
            if self.comparing:
                add(line, label(str(row["score"] or "—"), "", self.widths[4]))
                add(
                    line,
                    label(
                        time.strftime("%d %b %H:%M", time.localtime(row["checked"]))
                        if row["checked"]
                        else "—",
                        "small",
                        self.widths[5],
                    ),
                )
            add_star(line, self, key)
            export = add(
                line,
                icon_button(
                    "document-save-symbolic",
                    f"Export {row['name']} · Save .ovpn or send to phone",
                    lambda k=key: self.export(k),
                ),
            )
            export.set_size_request(34, -1)
            b = add(
                line,
                button(
                    "Connected" if current else "Connect",
                    lambda k=key: self.connect(k),
                    "connect",
                ),
            )
            b.set_size_request(104, -1)
            if current:
                b.set_sensitive(False)
            else:
                self.connects.append(b)
            if current:
                styled(widget, "active-row")
            self.row_cache[key] = (widget, signature, check, b)
            widget.show_all()
        self.syncing = False
        self.table.invalidate_sort()
        self.busy()

    def busy(self):
        self.updates.render()
        self.personal.update()
        running = self.proc is not None
        self.refresh.set_sensitive(
            not running and not self.loading and not self.updating_catalog
        )
        self.disconnect_button.set_sensitive(bool(self.uuid) and not running)
        self.test.set_sensitive(bool(self.current) and not running)
        self.export_current.set_visible(bool(self.uuid and self.current))
        self.export_current.set_sensitive(not running)
        self.top_five.set_sensitive(bool(self.visible))
        self.quick.set_sensitive(not running and bool(self.quick_pool()))
        for b in [self.resume, self.scanbutton, *self.connects]:
            b.set_sensitive(not running)
        self.compare.set_label(f"Test selected ({len(self.selected)})")
        self.compare.set_sensitive(bool(self.selected) and not running)
        self.stop.set_sensitive(running and not self.cancelled)
        self.clear.set_sensitive(bool(self.selected))
        hidden = len(self.selected - self.visible)
        self.selected_info.set_text(
            f"{hidden} selected outside this view"
            if hidden
            else f"{len(self.visible)} eligible"
        )
        if self.mini:
            self.mini.busy()
        self.idle_info.set_visible(not running)
        self.stop.set_visible(running)
        self.updating = True
        self.all.set_sensitive(bool(self.visible))
        self.all.set_active(bool(self.visible) and self.visible <= self.selected)
        self.all.set_inconsistent(
            bool(self.visible & self.selected) and not self.visible <= self.selected
        )
        self.updating = False

    def toggle_all(self, b):
        if self.updating:
            return
        if self.visible <= self.selected:
            self.selected -= self.visible
        else:
            self.selected |= self.visible
        self.render()

    def select_top(self):
        self.selected = set(self.ordered_ids[:5])
        self.render()

    def toggle(self, b, number):
        if self.syncing:
            return
        (self.selected.add if b.get_active() else self.selected.discard)(number)
        self.busy()

    def unselect(self):
        self.selected.clear()
        self.render()

    def favorite(self, key):
        self.favs.symmetric_difference_update([key])
        FAVORITES.write_text(json.dumps(sorted(self.favs)))
        self.update_tabs()
        if self.mini and self.mini.window.get_visible():
            self.mini.render()
        self.render()

    def confirm(self, title, detail, args, *, servers=None):
        action = "Continue"
        if self.personal_uuid and args[0] != "personal":
            args = [*args, "--switch-from", self.personal_uuid]
            if args[0] == "speed":
                action = "Switch and test"
                plan = "NetworkManager will try to reconnect it after testing or cancellation."
            else:
                action = "Switch VPN"
                plan = "If the new connection fails, VPNRank will try to reconnect your personal VPN."
            detail += (
                f"\n\nThis will disconnect {self.current} after the login check. {plan} "
                "NetworkManager may ask for its password."
            )
        d = Gtk.MessageDialog(
            transient_for=self.active_window(),
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.CANCEL,
            text=title,
        )
        d.format_secondary_text(
            detail
            + "\n\nSwitching can briefly expose traffic outside the VPN. Recovery is best effort."
        )
        if servers:
            review = add(
                d.get_message_area(), Gtk.Expander(label="Review selected servers")
            )
            review.set_resize_toplevel(True)
            scroll = styled(Gtk.ScrolledWindow(), "shell logbox")
            scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroll.set_min_content_height(88)
            review.add(scroll)
            listing = Gtk.TextView(
                editable=False,
                cursor_visible=False,
                wrap_mode=Gtk.WrapMode.WORD_CHAR,
                left_margin=8,
                right_margin=8,
                pixels_above_lines=3,
                pixels_below_lines=3,
            )
            listing.get_buffer().set_text("\n".join(servers))
            scroll.add(listing)
            review.show_all()
        d.add_button(action, Gtk.ResponseType.OK)
        answer = d.run()
        d.destroy()
        if answer == Gtk.ResponseType.OK:
            self.launch(args)

    def export(self, key):
        export_dialog.show(self.active_window(), key, lambda: UDP(TEMPLATE, CACHE))

    def connect(self, key):
        self.confirm(
            "Connect to " + key.split("@")[0] + "?",
            f"Recheck {key}, switch and run {self.prefs['single']} downloads. The new VPN stays active on success.",
            ["use", "--switch", key, "--samples", str(self.prefs["single"])],
        )

    def quick_pool(self):
        if self.comparing and self.selected:
            return self.visible & self.selected
        return self.visible

    def quick_compare(self):
        pool = self.quick_pool()
        candidates = [(r["id"], r["key"]) for r in self.rows if r["id"] in pool]
        ranks = {
            r["key"].split("@", 1)[1]: r.get("priority", discovery.UNKNOWN)
            for r in self.rows
            if r["id"] in pool
        }
        chosen = discovery.shortlist(candidates, ranks)
        if not chosen:
            return
        names = ", ".join(key.split("@")[0] for _, key in chosen)
        detail = (
            f"{names}\n\nTwo samples each, up to {4 * len(chosen)} MB total. "
            "Recent reliable speeds come first, then successful logins without speed results. "
            "Your manual selection and unfinished tests are kept."
        )
        if not self.personal_uuid:
            detail += " VPNRank will try to restore the starting connection."
        self.confirm(
            f"Quick compare · {len(chosen)} of {len(pool)} eligible",
            detail,
            [
                "speed",
                "--quick",
                *(str(number) for number, _ in chosen),
                "--switch",
                "-j",
                str(min(3, self.prefs["workers"])),
            ],
        )

    def batch(self):
        ids = sorted(self.selected)
        by_id = {r["id"]: r["name"] for r in self.rows if r["id"] in self.selected}
        names = [by_id[i] for i in ids]
        samples = self.prefs["samples"]
        detail = f"{samples} samples each, up to {2 * samples * len(ids):,} MB total."
        if len(names) <= 4:
            detail = ", ".join(names) + "\n\n" + detail
            names = None
        if not self.personal_uuid:
            detail += (
                " The selected server stays connected on success."
                if len(ids) == 1
                else " VPNRank will try to restore your starting VPN afterward."
            )
        self.confirm(
            f"Compare {len(ids)} servers?" if len(ids) > 1 else "Test this server?",
            detail,
            [
                "speed",
                *map(str, ids),
                "--switch",
                "--samples",
                str(samples),
            ],
            servers=names,
        )

    def preferences(self, settings=False, *, show_updates=False):
        if self.needs_setup and not settings:
            self.setup()
            return
        d = Gtk.Dialog(
            title="Settings" if settings else "Find servers",
            transient_for=self.active_window(),
            modal=True,
        )
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button(
            "Save settings" if settings else "Start checks", Gtk.ResponseType.OK
        )
        d.set_default_size(490, -1)
        outer = d.get_content_area()
        outer.set_border_width(10)
        col = box(True, 6)
        col.set_border_width(8)
        if settings:
            tabs = add(outer, Gtk.Notebook(), True)
            tabs.append_page(col, Gtk.Label(label="Scan defaults"))
            speed = box(True, 12)
            speed.set_border_width(16)
            tabs.append_page(speed, Gtk.Label(label="Speed tests"))
            connection = box(True, 10)
            connection.set_border_width(16)
            tabs.append_page(connection, Gtk.Label(label="Connection"))
            configure = setup_dialog.connection_settings(
                connection, d, self.needs_setup, lambda: UDP(TEMPLATE, CACHE)
            )
            configure.set_sensitive(not self.proc and not self.updating_catalog)
            daily = self.updates.add_tab(tabs)
            controls = {}
            for key, title in [
                ("single", "Samples for Connect and Test current VPN"),
                ("samples", "Samples per server for Test selected"),
            ]:
                add(speed, Gtk.Label(label=title, xalign=0))
                controls[key] = add(speed, Gtk.SpinButton.new_with_range(2, 20, 1))
                controls[key].set_value(self.prefs[key])
            add(
                speed,
                Gtk.Label(
                    label="Each sample downloads 2 MB. Resumed tests keep their original sample count.",
                    xalign=0,
                    wrap=True,
                ),
            )
        else:
            add(outer, col, True)
            add(
                col,
                Gtk.Label(
                    label="Checks use your saved OpenVPN login over the regular network. Your current VPN stays connected.",
                    wrap=True,
                    xalign=0,
                ),
            )

        add(col, Gtk.Label(label="Which addresses should be checked?", xalign=0))
        mode = add(
            col,
            dropdown(
                [
                    "Skip addresses checked in the last hour",
                    "Only addresses never checked",
                    "Repeat all checks",
                    "Smart scan · Find working servers first",
                ]
            ),
        )
        mode.set_active(self.prefs["mode"])
        smart = add(col, box())
        add(smart, Gtk.Label(label="Stop after this many new logins", xalign=0), True)
        goal = add(smart, Gtk.SpinButton.new_with_range(1, 50, 1))
        goal.set_value(self.prefs["goal"])
        smart.set_tooltip_text(
            "Try recent winners first and skip addresses checked in the last hour."
        )
        smart.show_all()
        smart.set_no_show_all(True)
        countries = add(col, box())
        add(countries, Gtk.Label(label="Countries", xalign=0))
        region = add(countries, Gtk.MenuButton(), True)
        pop = Gtk.Popover.new(region)
        menu = box(True, 6)
        menu.set_border_width(10)
        pop.add(menu)
        query = add(menu, Gtk.SearchEntry(placeholder_text="Search countries"))
        listing = add(menu, Gtk.ScrolledWindow())
        listing.set_size_request(350, 215)
        choices = box(True, 3)
        listing.add(choices)
        names = ui_options.country_names()
        codes = {s["ExitCountry"] for s in self.catalog()}
        imported = codes == {"XX"}
        if imported:
            names["XX"] = "Imported profile"
        checks = {}

        def update(*_):
            picked = [names.get(k, k) for k, b in checks.items() if b.get_active()]
            region.set_label(
                (
                    "All countries"
                    if not picked
                    else picked[0]
                    if len(picked) == 1
                    else f"{len(picked)} countries selected"
                )
                + "   ▾"
            )

        for code in sorted(codes, key=lambda c: names.get(c, c)):
            b = add(
                choices, Gtk.CheckButton(label=f"{names.get(code, code)}  ({code})")
            )
            checks[code] = b
            b.set_active(code in self.prefs["countries"])
            b.connect("toggled", update)

        def reset():
            for b in checks.values():
                b.set_active(False)
            query.set_text("")

        def search(entry):
            for b in checks.values():
                b.set_visible(entry.get_text().casefold() in b.get_label().casefold())

        query.connect("search-changed", search)
        bottom = add(menu, box())
        add(bottom, button("All countries", reset), True)
        add(bottom, button("Done", pop.popdown), True)
        region.set_popover(pop)
        menu.show_all()
        update()
        outside = add(col, Gtk.CheckButton(label="Exclude Switzerland"))
        outside.set_active(self.prefs["outside"])
        parallel = add(col, box())
        add(parallel, Gtk.Label(label="Simultaneous logins", xalign=0), True)
        workers = add(parallel, Gtk.SpinButton.new_with_range(1, 10, 1))
        workers.set_value(self.prefs["workers"])
        full = add(col, Gtk.CheckButton(label="Try additional UDP ports (slower)"))
        full.set_active(self.prefs["full"])

        def adjust(*_):
            smart.set_visible(mode.get_active() == 3)
            full.set_sensitive(mode.get_active() != 1 and not imported)
            if not full.get_sensitive():
                full.set_active(False)

        if imported:
            full.set_label("Use the UDP ports from the imported profile")
            outside.set_sensitive(False)
            outside.set_active(False)
        mode.connect("changed", adjust)
        adjust()
        d.show_all()
        if settings and show_updates:
            tabs.set_current_page(-1)
        response = d.run()
        if response == 101:
            d.destroy()
            self.setup()
            return
        if response == Gtk.ResponseType.OK:
            prefs = {
                **self.prefs,
                "mode": mode.get_active(),
                "goal": goal.get_value_as_int(),
                "workers": workers.get_value_as_int(),
                "outside": outside.get_active(),
                "full": full.get_active(),
                "countries": [k for k, b in checks.items() if b.get_active()],
            }
            if settings:
                prefs["daily_updates"] = daily.get_active()
                prefs.update({k: b.get_value_as_int() for k, b in controls.items()})
                temp = SETTINGS.with_suffix(".tmp")
                temp.write_text(json.dumps(prefs))
                temp.replace(SETTINGS)
                self.prefs = prefs
                self.status.set_text("Settings saved")
                self.updates.maybe_check()
            else:
                self.launch(ui_options.scan_args(prefs))
        d.destroy()

    def catalog(self):
        try:
            return UDP(TEMPLATE, CACHE).servers.values()
        except (RuntimeError, ValueError, OSError, dbus.DBusException):
            return []

    def disconnect(self):
        uid = self.uuid
        if not uid:
            return
        dialog = Gtk.MessageDialog(
            transient_for=self.active_window(),
            modal=True,
            message_type=Gtk.MessageType.WARNING,
            buttons=Gtk.ButtonsType.CANCEL,
            text="Disconnect " + self.current.split("@")[0] + "?",
        )
        dialog.format_secondary_text(
            "Your traffic may use the regular internet connection. If automatic recovery is running, VPNRank will stop that monitor first."
        )
        dialog.add_button("Disconnect", Gtk.ResponseType.OK)
        answer = dialog.run()
        dialog.destroy()
        if answer == Gtk.ResponseType.OK:
            self.launch(["disconnect", "--uuid", uid])

    def make_activity(self):
        page = box(True, 10)
        self.pages.add_titled(page, "activity", "Activity")
        tools = add(page, box())
        self.log_search = add(tools, Gtk.SearchEntry(), True)
        self.log_search.set_placeholder_text("Search activity by server, IP or message")
        self.log_filter = add(tools, dropdown(["All activity", "Successes", "Issues"]))
        self.follow = add(tools, Gtk.CheckButton(label="Follow latest"))
        self.follow.set_active(True)
        self.copy_log = add(tools, button("Copy visible", self.copy_activity))
        self.copy_log.set_tooltip_text(
            "Copies visible messages, including any server IP addresses"
        )
        add(tools, button("Clear log", self.clear_activity))
        scroll = add(page, styled(Gtk.ScrolledWindow(), "logbox"), True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.log = Gtk.TextView(
            editable=False,
            cursor_visible=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            left_margin=16,
            right_margin=16,
            top_margin=10,
            bottom_margin=10,
            pixels_above_lines=6,
            pixels_below_lines=6,
        )
        # Keep proportional timestamps and event labels in aligned columns.
        tabs = Pango.TabArray.new(2, True)
        tabs.set_tab(0, Pango.TabAlign.LEFT, 80)
        tabs.set_tab(1, Pango.TabAlign.LEFT, 180)
        self.log.set_tabs(tabs)
        scroll.add(self.log)
        self.log_position = scroll.get_vadjustment()
        self.log_position.connect("changed", self.scroll_log)
        buf = self.log.get_buffer()
        for name, color in [
            ("time", "#8b9db7"),
            ("success", "#68e1bf"),
            ("warning", "#ffba86"),
            ("info", "#90bdfd"),
            ("start", "#d0b4ff"),
        ]:
            buf.create_tag(
                name, foreground=color, weight=400 if name == "time" else 700
            )
        self.log_info = add(page, label("", "small"))
        self.log_filter.connect("changed", self.redraw_activity)
        self.log_search.connect("changed", self.redraw_activity)
        self.follow.connect("toggled", self.scroll_log)
        self.pages.connect("notify::visible-child", self.scroll_log)
        self.visible_events = 0
        self.redraw_activity()

    def scroll_log(self, *_):
        if (
            self.follow.get_active()
            and self.pages.get_visible_child_name() == "activity"
        ):
            pos = self.log_position
            pos.set_value(max(0, pos.get_upper() - pos.get_page_size()))

    def clear_activity(self):
        self.events.clear()
        self.redraw_activity()

    def copy_activity(self):
        buf = self.log.get_buffer()
        text = buf.get_text(*buf.get_bounds(), False)
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(text, -1)
        self.status.set_text(f"Copied {self.visible_events} visible events")

    def record(self, event):
        if not event:
            return
        if len(self.events) == self.events.maxlen and self.matches(*self.events[0]):
            buf = self.log.get_buffer()
            buf.delete(buf.get_start_iter(), buf.get_iter_at_line(1))
            self.visible_events -= 1
        entry = (time.strftime("%H:%M:%S"), event)
        self.events.append(entry)
        self.append_event(*entry)
        self.update_log_info()

    def matches(self, stamp, event):
        mode = [None, "success", "warning"][self.log_filter.get_active()]
        query = self.log_search.get_text().strip().casefold()
        return (
            not mode or event.kind == mode
        ) and query in f"{stamp} {event.title} {event.message}".casefold()

    def append_event(self, stamp, event):
        if not self.matches(stamp, event):
            return
        buf = self.log.get_buffer()
        if not self.visible_events:
            buf.set_text("")
        buf.insert_with_tags_by_name(buf.get_end_iter(), stamp + "\t", "time")
        buf.insert_with_tags_by_name(buf.get_end_iter(), event.title + "\t", event.kind)
        buf.insert(buf.get_end_iter(), event.message + "\n")
        self.visible_events += 1

    def redraw_activity(self, *_):
        self.log.get_buffer().set_text("")
        self.visible_events = 0
        for entry in self.events:
            self.append_event(*entry)
        self.update_log_info()

    def update_log_info(self):
        if not self.visible_events:
            self.log.get_buffer().set_text(
                "No matching events."
                if self.events
                else "No activity yet. Find servers or run a speed test to see live updates here."
            )
        self.log_info.set_text(
            f"{self.visible_events} of {len(self.events)} events   ·   Local time   ·   This session only"
        )
        self.copy_log.set_sensitive(bool(self.visible_events))
        self.scroll_log()

    def launch(self, args):
        if self.updates.job == "install":
            self.status.set_text("Wait for the AppImage update to finish.")
            return
        if self.proc:
            return
        self.test_profile = (
            (self.current, self.uuid or self.personal_uuid)
            if args[0] == "current"
            else None
        )
        self.job = activity.TITLES[args[0]]
        self.smart_goal = None
        if args[0] == "scan" and "--smart" in args:
            self.smart_goal = int(args[args.index("--smart") + 1])
            self.job = "Smart scan"
        if args[0] == "speed" and "--quick" in args:
            self.job = "Quick compare"
        self.batch_step = None
        self.log_search.set_text("")
        self.log_filter.set_active(0)
        self.follow.set_active(True)
        self.started = time.monotonic()
        self.job_warning = False
        self.result = ""
        self.progress.show()
        self.counts.set_text(self.job + "   ·   Starting…")
        self.bar.set_fraction(0)
        self.record(activity.Event("start", "Started", self.job))
        self.pages.set_visible_child_name("activity")
        self.cancelled = False
        self.status.set_text("Starting…")
        env = dict(os.environ, PYTHONUNBUFFERED="1", NO_COLOR="1", VPNRANK_DESKTOP="1")
        try:
            self.proc = subprocess.Popen(
                [sys.executable, str(ROOT / "vpn"), *args],
                cwd=ROOT,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
            )
        except OSError as exc:
            self.status.set_text(str(exc))
            self.record(activity.Event("warning", "Launch", str(exc)))
            self.progress.hide()
            return
        self.busy()

        def read(proc):
            last = ""
            for line in proc.stdout:
                if line.strip():
                    last = line.strip()
                    GLib.idle_add(self.output, last)
            proc.stdout.close()
            GLib.idle_add(self.finished, proc.wait(), last)

        threading.Thread(target=read, args=(self.proc,), daemon=True).start()

    def output(self, line):
        match = re.match(r"CATALOG.*?(\d+) to check.*?(\d+) skipped", line)
        if match:
            self.counts.set_text(f"{match[1]} to check   ·   {match[2]} skipped")
            if not int(match[1]):
                self.result = "No new addresses to check"
                self.bar.set_fraction(1)
        match = re.match(r"PROGRESS\s+(\d+)/(\d+)\s+(\d+) passed\s+([\d.]+)s", line)
        if match:
            done, total, hits = map(int, match.groups()[:3])
            if self.smart_goal:
                self.bar.set_fraction(min(hits / self.smart_goal, 1))
                self.result = f"{hits} of {self.smart_goal} logins   ·   {done} checked"
                self.counts.set_text(f"{self.result}   ·   {int(float(match[4]))}s")
                return
            self.bar.set_fraction(done / max(total, 1))
            self.result = f"{done} of {total} checked   ·   {hits} passed"
            self.counts.set_text(
                f"{self.result}   ·   {total - done} remaining   ·   {ui_options.eta(done, total, float(match[4]))}"
            )
            return
        match = re.match(r"(MEASURE|RECHECK)\s+(\d+)/(\d+)\s+ID (\d+)\s+(\S+)", line)
        if match:
            step, index, total, number, name = match.groups()
            self.counts.set_text(
                f"{step.title()} {index} of {total}   ·   ID {number}   ·   {name.split('@')[0]}"
            )
            self.bar.set_fraction((int(index) - 1) / max(1, int(total)))
            if step == "MEASURE":
                self.batch_step = (int(index), int(total), name.split("@")[0])
        sample = re.match(r"(\d+) / (\d+)\s+(.+)", line)
        if sample:
            index, total, name = self.batch_step or (1, 1, "")
            prefix = f"{name}   ·   Server {index}/{total}   ·   " if name else ""
            self.counts.set_text(
                f"{prefix}Sample {sample[1]} of {sample[2]}   ·   {sample[3]}"
            )
            self.bar.set_fraction(
                (index - 1 + int(sample[1]) / max(1, int(sample[2]))) / max(1, total)
            )
        if line.startswith("PASS") and " ID " in line:
            self.reload()
        if self.test_profile and self.test_profile == (
            self.current,
            self.uuid or self.personal_uuid,
        ):
            result = re.fullmatch(
                r"current\s+\d+/\d+\s+([\d.]+)\s+(\d+) ms\s+\d+", line
            )
            if result:
                self.latest_test = (float(result[1]), int(result[2]))
                self.update_connection()
        event = activity.event(line)
        if not event:
            return
        self.record(event)
        if event.kind == "warning":
            self.job_warning = True
        if event.title == "Failed":
            self.result = event.message
        if event.title == "Result" and not self.result:
            self.result = event.message
        if event.title in {"Done", "Best"}:
            self.bar.set_fraction(1)
            self.counts.set_text(event.message)
        if event.title in {"Saved", "Pending", "Best", "Done"}:
            self.result = event.message
        self.status.set_text(f"{event.title}   ·   {event.message}")

    def finished(self, code, last):
        self.proc = None
        self.reload()
        self.poll()
        self.busy()
        duration = int(time.monotonic() - self.started)
        elapsed = (
            f"{duration // 60}m {duration % 60:02d}s"
            if duration >= 60
            else f"{duration}s"
        )
        title = (
            "Stopped"
            if self.cancelled
            else "Failed"
            if code
            else "Review"
            if self.job_warning
            else "Finished"
        )
        msg = last if code and not self.cancelled else self.result or self.job
        self.progress.hide()
        hint = ui_options.auth_hint(last)
        if hint:
            msg = hint
            dialog = Gtk.MessageDialog(
                transient_for=self.active_window(),
                modal=True,
                message_type=Gtk.MessageType.WARNING,
                buttons=Gtk.ButtonsType.CLOSE,
                text="VPN login stopped",
            )
            dialog.format_secondary_text(
                hint + "\n\n" + last + "\n\nCompleted results are saved."
            )
            dialog.run()
            dialog.destroy()
        summary = f"{msg}   ·   {elapsed}"
        self.record(
            activity.Event(
                "success" if title == "Finished" else "warning", title, summary
            )
        )
        self.status.set_text(f"{title}   ·   {summary}")

    def cancel(self):
        if self.proc and self.proc.poll() is None and not self.cancelled:
            self.cancelled = True
            self.proc.send_signal(signal.SIGINT)
            self.status.set_text("Stopping and cleaning up…")
            self.busy()

    def quit(self):
        if not self.closing():
            self.window.destroy()

    def closing(self, *_):
        if self.updates.job == "install":
            self.status.set_text(
                "Wait for the AppImage update to finish before closing."
            )
            return True
        if self.wizard and self.wizard.running:
            self.wizard.dialog.present()
            return True
        if self.proc:
            if not self.window.get_visible():
                self.show_dashboard()
            self.pages.set_visible_child_name("activity")
            self.status.set_text("Use Stop and wait for cleanup before closing.")
            return True
        return False


def theme():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(ROOT / "dashboard.css"))
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def activate(app, mini=False):
    if not getattr(app, "panel", None):
        theme()
        win = Gtk.ApplicationWindow(application=app)
        app.panel = Panel(win)
        app.panel.tray = tray_for(app.panel)
    if mini:
        app.panel.show_mini()
    else:
        app.panel.show_dashboard()


def command_line(app, command):
    activate(app, command.get_options_dict().contains("mini"))
    return 0


if __name__ == "__main__":
    app = Gtk.Application(
        application_id="local.vpnrank.Desktop",
        flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
    )
    app.add_main_option(
        "mini", 0, GLib.OptionFlags.NONE, GLib.OptionArg.NONE, "Open mini mode", None
    )
    app.connect("activate", activate)
    app.connect("command-line", command_line)
    sys.exit(app.run(sys.argv))
