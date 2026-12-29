"""Shared GTK widgets, compact server picker and optional tray menu."""

import re
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GObject, Gtk, Pango

ROOT = Path(__file__).resolve().parent


def box(vertical=False, gap=10):
    return Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL
        if vertical
        else Gtk.Orientation.HORIZONTAL,
        spacing=gap,
    )


def add(parent, widget, grow=False):
    parent.pack_start(widget, grow, grow, 0)
    return widget


def styled(widget, css):
    for cls in css.split():
        widget.get_style_context().add_class(cls)
    return widget


def label(text, css="", width=0):
    item = styled(Gtk.Label(label=text, xalign=0), css)
    item.set_ellipsize(Pango.EllipsizeMode.END)
    item.set_size_request(width or -1, -1)
    return item


def button(title, callback, css=""):
    b = styled(Gtk.Button(label=title), css)
    b.connect("clicked", lambda _: callback())
    return b


def dropdown(items):
    combo = Gtk.ComboBoxText()
    for item in items:
        combo.append_text(item)
    combo.set_active(0)
    return combo


def logo(size):
    return Gtk.Image.new_from_pixbuf(
        GdkPixbuf.Pixbuf.new_from_file_at_scale(
            str(ROOT / "vpnrank.svg"), size, size, True
        )
    )


def icon_button(name, hint, callback, css=""):
    item = styled(
        Gtk.Button.new_from_icon_name(name, Gtk.IconSize.BUTTON), "icon " + css
    )
    item.set_tooltip_text(hint)
    item.get_accessible().set_name(hint)
    item.connect("clicked", lambda _: callback())
    return item


def country(row):
    return "UK" if row["name"] == "CH-UK#2" else row["name"][:2]


def matches(row, query, countries):
    return (
        query
        in f"{row['city']} {row['key']} {row['id'] or ''} {countries.get(country(row), '')}".casefold()
    )


def add_location(line, row, show_id=False):
    code = country(row)
    iso = "GB" if code == "UK" else code
    flag = (
        "".join(chr(0x1F1E6 + ord(c) - 65) for c in iso)
        if re.fullmatch("[A-Z]{2}", iso)
        else "•"
    )
    emblem = add(line, label(flag, "flag", 32))
    emblem.set_tooltip_text(code)
    place = add(line, box(True, 1), True)
    add(place, label(row["city"], "city"))
    ident = f"   ·   ID {row['id']}" if row["id"] else "   ·   History"
    add(place, label(row["name"] + (ident if show_id else ""), "small"))
    checked = (
        time.strftime("%d %b %Y %H:%M", time.localtime(row["checked"]))
        if row["checked"]
        else "Unknown"
    )
    place.set_tooltip_text(
        f"{row['key']}\nLast check   {checked}\nScore   {row['score'] or '—'}"
    )


def add_star(line, panel, key):
    fav = key in panel.favs
    star = add(
        line,
        button(
            "★" if fav else "☆",
            lambda: panel.favorite(key),
            "star starred" if fav else "star",
        ),
    )
    star.set_size_request(32, -1)
    star.set_tooltip_text("Remove from favorites" if fav else "Add to favorites")
    star.get_accessible().set_name(star.get_tooltip_text() + " " + key.split("@")[0])


class Mini:
    """A compact window backed by the same connection, jobs and favorites."""

    def __init__(self, panel, window=None):
        self.panel = panel
        self.window = window or Gtk.Window(title="VPNRank Mini")
        self.window.set_icon_from_file(str(ROOT / "vpnrank.svg"))
        self.window.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.window.set_default_size(400, 550)
        self.window.set_resizable(False)
        self.window.connect("delete-event", self.close)
        main = styled(box(True, 10), "shell mini")
        main.set_border_width(14)
        self.window.add(main)
        header = add(main, box(False, 6))
        add(header, logo(24))
        add(header, label("VPNRank", "brand"), True)
        self.hide_button = add(
            header, icon_button("go-down-symbolic", "Hide to tray", panel.hide_to_tray)
        )
        self.hide_button.set_no_show_all(True)
        add(header, button("Dashboard", panel.show_dashboard))
        card = add(main, styled(box(False, 6), "hero"))
        status = add(card, box(True, 3), True)
        self.state = add(status, label("", "caption"))
        self.location = add(status, label("", "location"))
        self.info = add(status, label("", "small"))
        self.test = add(
            card,
            icon_button(
                "media-playback-start-symbolic",
                "Test current VPN speed",
                panel.test_current,
            ),
        )
        self.export = add(
            card,
            icon_button(
                "document-save-symbolic",
                "Save .ovpn or send to phone",
                lambda: panel.export(panel.current),
            ),
        )
        self.export.set_valign(Gtk.Align.CENTER)
        self.disconnect = add(
            card,
            icon_button(
                "system-shutdown-symbolic", "Disconnect", panel.disconnect, "danger"
            ),
        )
        self.test.set_valign(Gtk.Align.CENTER)
        self.disconnect.set_valign(Gtk.Align.CENTER)
        tools = add(main, box(False, 6))
        self.search = add(tools, Gtk.SearchEntry(), True)
        self.search.set_placeholder_text("Search servers")
        self.search.connect("search-changed", lambda *_: self.render())
        self.favs = add(tools, styled(Gtk.ToggleButton(label="★"), "mini-fav"))
        self.favs.set_tooltip_text("Show favorites only")
        self.favs.connect("toggled", lambda *_: self.render())
        self.sort = add(tools, dropdown(["Score", "Speed", "TCP"]))
        self.sort.connect("changed", lambda *_: self.render())
        scroll = add(main, Gtk.ScrolledWindow(), True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(282)
        self.list = Gtk.ListBox()
        self.list.set_selection_mode(Gtk.SelectionMode.NONE)
        scroll.add(self.list)
        self.empty = label("", "small")
        self.list.set_placeholder(self.empty)
        self.empty.show()
        footer = add(main, styled(box(False, 6), "footer"))
        message = add(footer, label("", "small"), True)
        panel.status.bind_property(
            "label", message, "label", GObject.BindingFlags.SYNC_CREATE
        )
        message.connect("notify::label", lambda w, *_: w.set_tooltip_text(w.get_text()))
        add(footer, button("Activity", self.activity))
        self.actions = []
        self.snapshot = None
        main.show_all()

    def show(self):
        self.hide_button.set_visible(
            bool(self.panel.tray and self.panel.tray.connected)
        )
        self.update()
        self.window.present()

    def close(self, *_):
        self.panel.show_dashboard()
        return True

    def activity(self):
        self.panel.navigate(2)
        self.panel.show_dashboard()

    def update(self):
        p = self.panel
        self.state.set_text(p.state_label.get_text())
        context = self.state.get_style_context()
        (context.add_class if p.current else context.remove_class)("green")
        self.location.set_text(p.location.get_text())
        self.info.set_text(
            f"{p.measures[0].get_text()} Mbps   ·   {p.measures[1].get_text()} ms"
            if p.measures[0].get_text() != "—"
            else p.profile.get_text()
        )
        self.render()

    def busy(self):
        p = self.panel
        self.test.set_sensitive(p.test.get_sensitive())
        self.export.set_visible(p.export_current.get_visible())
        self.export.set_sensitive(p.export_current.get_sensitive())
        self.disconnect.set_sensitive(p.disconnect_button.get_sensitive())
        for action in self.actions:
            action.set_sensitive(not p.proc)

    def render(self):
        p = self.panel
        query = self.search.get_text().strip().casefold()
        fav = self.favs.get_active()
        mode = self.sort.get_active()
        snapshot = (p.rows, p.current, frozenset(p.favs), query, fav, mode)
        if self.snapshot == snapshot:
            self.busy()
            return
        self.snapshot = snapshot
        visible = [
            r
            for r in p.rows
            if matches(r, query, p.countries) and (not fav or r["key"] in p.favs)
        ]
        visible.sort(key=sort_key(mode))
        for child in self.list.get_children():
            child.destroy()
        self.actions = []
        self.empty.set_text(
            "No favorites match"
            if fav
            else "No matches"
            if query
            else "Find servers in the dashboard"
        )
        for row in visible:
            key = row["key"]
            line = box(False, 6)
            self.list.add(line)
            add_location(line, row)
            text = (
                f"{row['tcp']} ms"
                if mode == 2 and row["tcp"]
                else f"{row['speed']:.2f} Mbps"
                if row["speed"]
                else "—"
            )
            add(line, label(text, "small"))
            add_star(line, p, key)
            if key == p.current:
                styled(line.get_parent(), "active-row")
                item = add(line, label("✓", "green city", 32))
                item.set_tooltip_text("Connected")
                item.set_xalign(0.5)
            else:
                action = add(
                    line,
                    icon_button(
                        "go-next-symbolic",
                        "Connect to " + row["name"],
                        lambda k=key: p.connect(k),
                    ),
                )
                self.actions.append(action)
        self.list.show_all()
        self.busy()


def sort_key(mode):
    return [lambda r: -r["score"], lambda r: -r["speed"], lambda r: r["tcp"] or 999999][
        mode
    ]


class Tray:
    """Optional StatusNotifier menu. Only hide windows with a connected host."""

    def __init__(self, panel, api):
        self.api = api
        self.indicator = api.Indicator.new(
            "vpnrank",
            str(ROOT / "vpnrank.svg"),
            api.IndicatorCategory.APPLICATION_STATUS,
        )
        self.indicator.set_title("VPNRank")
        self.menu = Gtk.Menu()
        self.status = Gtk.MenuItem(label="VPNRank")
        self.status.set_sensitive(False)
        self.menu.append(self.status)
        for title, action in [
            ("Mini mode", panel.show_mini),
            ("Dashboard", panel.show_dashboard),
            ("Hide to tray", panel.hide_to_tray),
            ("Quit VPNRank", panel.quit),
        ]:
            if title == "Quit VPNRank":
                self.menu.append(Gtk.SeparatorMenuItem())
            item = Gtk.MenuItem(label=title)
            item.connect("activate", lambda _, fn=action: fn())
            self.menu.append(item)
        self.menu.show_all()
        self.indicator.set_menu(self.menu)
        self.indicator.connect(
            "connection-changed", lambda _, ready: panel.tray_changed(ready)
        )
        self.indicator.set_status(api.IndicatorStatus.ACTIVE)

    @property
    def connected(self):
        return self.indicator.props.connected

    def update(self, text):
        if self.status.get_label() != text:
            self.status.set_label(text)

    def close(self):
        self.indicator.set_status(self.api.IndicatorStatus.PASSIVE)


def tray_for(panel):
    import importlib

    for name in ("AyatanaAppIndicator3", "AppIndicator3"):
        try:
            gi.require_version(name, "0.1")
            api = importlib.import_module("gi.repository." + name)
        except (ImportError, ValueError):
            continue
        return Tray(panel, api)
    return None
