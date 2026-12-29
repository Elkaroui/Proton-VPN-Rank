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
from pathlib import Path

import dbus
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango

import discovery
import monitor
import records
import ui_options
from udp import UDP

ROOT = Path(__file__).resolve().parent
STATE = records.STATE
SETTINGS = STATE / "preferences.json"
FAVORITES = STATE / "favorites.json"
CACHE = Path.home() / ".cache/Proton/VPN/serverlist.json"
TEMPLATE = "ch-uk-02.protonvpn.udp"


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


def load_servers():
    if not CACHE.is_file():
        raise RuntimeError("Sign in to Proton VPN to load the server list, then click Refresh.")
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
    for raw in names.splitlines():
        line, uid = raw.rsplit(":", 1)
        if line.endswith((":vpn", ":wireguard")):
            name = line.rsplit(":", 1)[0].replace(r"\:", ":")
            if name.startswith("VPNRank-"):
                return name[8:].rsplit("-", 1)[0], uid
            return ("CH-UK#2", uid) if name == TEMPLATE else (name, None)
    return "", None


class Panel:
    def __init__(self, window):
        self.window = window
        window.set_title("VPNRank")
        window.set_icon_from_file(str(ROOT / "vpnrank.svg"))
        window.set_default_size(1080, 770)
        window.connect("delete-event", self.closing)
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.prefs = ui_options.read_settings(SETTINGS)
        self.uuid = None
        self.favs = (
            set(json.loads(FAVORITES.read_text())) if FAVORITES.exists() else set()
        )
        self.selected = set()
        self.rows = []
        self.proc = None
        self.current = ""
        self.cancelled = False
        main = styled(box(True, 15), "shell")
        main.set_border_width(22)
        window.add(main)
        top = add(main, box())
        add(
            top,
            Gtk.Image.new_from_pixbuf(
                GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(ROOT / "vpnrank.svg"), 38, 38, True
                )
            ),
        )
        add(top, label("VPNRank", "brand"), True)
        self.refresh = add(top, button("Refresh", self.reload))
        self.settings = add(top, button("Settings", lambda: self.preferences(True)))
        self.disconnect_button = add(
            top, button("Disconnect", self.disconnect, "danger")
        )
        self.resume = add(
            top,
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
        self.test = add(
            top,
            button(
                "Test current VPN",
                lambda: self.launch(
                    ["current", "--samples", str(self.prefs["single"])]
                ),
            ),
        )
        self.scanbutton = add(top, button("Find servers", self.preferences, "accent"))
        cards = add(main, box(False, 14))
        cards.set_homogeneous(True)
        self.cards = []
        for i, title in enumerate(["ACTIVE VPN", "BEST MEASURED", "RECENT LOGINS"]):
            col = add(
                cards,
                styled(box(True, 5), "card primarycard" if i == 0 else "card"),
                True,
            )
            add(col, label(title, "caption"))
            self.cards.append(
                (
                    add(col, label("…", "metric green" if i == 0 else "metric")),
                    add(col, label("", "muted")),
                )
            )
        self.progress = add(main, box(True, 6))
        self.progress.set_no_show_all(True)
        self.counts = add(self.progress, label("", "small"))
        self.bar = add(self.progress, Gtk.ProgressBar())
        self.counts.show()
        self.bar.show()
        tools = add(main, box())
        self.search = add(tools, Gtk.SearchEntry(), True)
        self.search.set_placeholder_text("Search city, server, ID or IP")
        self.filter = add(
            tools,
            dropdown(
                ["All servers", "Favorites", "Recent logins", "Untested", "Measured"]
            ),
        )
        self.sort = add(
            tools, dropdown(["Best score", "Fastest download", "Lowest TCP"])
        )
        self.compare = add(tools, button("Test selected", self.batch, "accent"))
        self.search.connect("search-changed", lambda *_: self.render())
        for combo in (self.filter, self.sort):
            combo.connect("changed", lambda *_: self.render())
        head = add(main, styled(box(False, 10), "head"))
        self.all = add(head, Gtk.CheckButton())
        self.all.set_tooltip_text("Select all visible servers with a recent login")
        self.all.connect("clicked", self.toggle_all)
        self.widths = [32, 0, 96, 79, 70, 58, 105, 104]
        for text, w in zip(
            [
                "",
                "LOCATION / SERVER",
                "MEDIAN",
                "TCP MAX",
                "PASSED",
                "SCORE",
                "LAST CHECK",
                "",
            ],
            self.widths,
        ):
            add(head, label(text, "caption", w), not w)
        scroll = add(main, Gtk.ScrolledWindow(), True)
        scroll.set_min_content_height(235)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.table = Gtk.ListBox()
        self.table.set_selection_mode(Gtk.SelectionMode.NONE)
        scroll.add(self.table)
        self.log = Gtk.TextView(
            editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR
        )
        logs = Gtk.ScrolledWindow()
        logs.set_size_request(-1, 115)
        logs.add(self.log)
        self.expander = add(main, Gtk.Expander(label="Activity log"))
        self.expander.add(logs)
        foot = add(main, styled(box(), "footer"))
        self.status = add(foot, label("Ready", "small"), True)
        self.clear = add(foot, button("Clear selection", self.unselect))
        self.stop = add(foot, button("Stop", self.cancel, "danger"))
        self.connects = []
        self.visible = set()
        self.reload()
        self.poll()
        GLib.timeout_add_seconds(6, self.poll)
        window.show_all()
        self.busy()

    def poll(self):
        try:
            current, self.uuid = active()
            self.disconnect_button.set_sensitive(bool(self.uuid) and not self.proc)
            detail = monitor.summary()
            if current != self.current:
                self.current = current
                self.render()
            main, sub = self.cards[0]
            main.set_text(current.split("@")[0] or "Disconnected")
            sub.set_text(
                detail.replace("Monitor observe  ·  ", "")
                if current
                else "No active VPN profile"
            )
            main.set_tooltip_text(current)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            self.status.set_text(str(exc))
        return True

    def reload(self):
        try:
            self.rows = load_servers()
            last = STATE / "last.json"
            saved = json.loads(last.read_text()) if last.exists() else {}
            targets = (saved.get("batch") or {}).get("targets", [])
            self.pending = sum(name not in saved.get("rows", {}) for _, name in targets)
            self.resume.set_visible(bool(self.pending))
            self.resume.set_label(f"Resume tests ({self.pending})")
        except (
            RuntimeError,
            ValueError,
            KeyError,
            OSError,
            subprocess.SubprocessError,
            sqlite3.Error,
            dbus.DBusException,
        ) as exc:
            self.status.set_text(f"Cannot load results. {exc}")
            return
        self.selected.intersection_update(r["id"] for r in self.rows if r["id"])
        best = next(
            (r for r in self.rows if r["score"] and r["ok"] == r["total"]), None
        )
        self.cards[1][0].set_text(best["city"] if best else "No tests yet")
        self.cards[1][1].set_text(
            f"{best['speed']:.2f} Mbps   ·   {best['tcp']} ms   ·   {best['name']}"
            if best
            else "Select a recent login to test"
        )
        self.cards[2][0].set_text(f"{sum(bool(r['id']) for r in self.rows)} servers")
        self.cards[2][1].set_text("Successful logins in the last 24 hours")
        self.render()
        self.status.set_text("Select servers to compare, or connect to one.")

    def render(self):
        q = self.search.get_text().lower().strip()
        mode = self.filter.get_active()

        def include(r):
            return (
                q in f"{r['city']} {r['key']} {r['id'] or ''}".lower()
                and [True, r["key"] in self.favs, r["id"], not r["speed"], r["speed"]][
                    mode
                ]
            )

        visible = list(filter(include, self.rows))
        visible.sort(
            key=[
                lambda r: -r["score"],
                lambda r: -r["speed"],
                lambda r: r["tcp"] or 999999,
            ][self.sort.get_active()]
        )
        self.visible = {r["id"] for r in visible if r["id"]}
        for child in self.table.get_children():
            child.destroy()
        self.connects = []
        if not visible:
            self.table.add(
                label("No matches. Change the filters or find servers.", "muted")
            )
        for row in visible:
            line = box(False, 10)
            self.table.add(line)
            check = add(line, Gtk.CheckButton())
            check.set_sensitive(bool(row["id"]))
            check.set_active(row["id"] in self.selected)
            check.connect("toggled", self.toggle, row["id"])
            key = row["key"]
            star = add(
                line,
                button(
                    "★" if key in self.favs else "☆",
                    lambda k=key: self.favorite(k),
                    "star",
                ),
            )
            star.set_size_request(32, -1)
            star.set_tooltip_text("Toggle favorite")
            place = add(line, box(True, 1), True)
            add(place, label(row["city"], "city"))
            ident = f"   ·   ID {row['id']}" if row["id"] else "   ·   History"
            add(place, label(row["name"] + ident, "small"))
            place.set_tooltip_text(
                key
                + "\nLast check  "
                + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["checked"]))
            )
            texts = [
                f"{row['speed']:.2f} Mbps" if row["speed"] else "—",
                f"{row['tcp']} ms" if row["tcp"] else "—",
                f"{row['ok']}/{row['total']}" if row["total"] else "—",
                str(row["score"] or "—"),
                time.strftime("%d %b %H:%M", time.localtime(row["checked"]))
                if row["checked"]
                else "—",
            ]
            for i, t in enumerate(texts):
                add(
                    line,
                    label(
                        t,
                        "green" if i == 0 and row["speed"] else "",
                        self.widths[i + 2],
                    ),
                )
            current = key == self.current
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
        self.table.show_all()
        self.busy()

    def busy(self):
        running = self.proc is not None
        self.disconnect_button.set_sensitive(bool(self.uuid) and not running)
        for b in [self.resume, self.test, self.scanbutton, *self.connects]:
            b.set_sensitive(not running)
        self.compare.set_label(f"Test selected ({len(self.selected)})")
        self.compare.set_sensitive(bool(self.selected) and not running)
        self.stop.set_sensitive(running and not self.cancelled)
        self.clear.set_sensitive(bool(self.selected))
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

    def toggle(self, b, number):
        (self.selected.add if b.get_active() else self.selected.discard)(number)
        self.busy()

    def unselect(self):
        self.selected.clear()
        self.render()

    def favorite(self, key):
        self.favs.symmetric_difference_update([key])
        FAVORITES.write_text(json.dumps(sorted(self.favs)))
        self.render()

    def confirm(self, title, detail, args):
        d = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.CANCEL,
            text=title,
        )
        d.format_secondary_text(
            detail
            + "\n\nSwitching can briefly expose traffic outside the VPN. Recovery is best effort."
        )
        d.add_button("Continue", Gtk.ResponseType.OK)
        answer = d.run()
        d.destroy()
        if answer == Gtk.ResponseType.OK:
            self.launch(args)

    def connect(self, key):
        self.confirm(
            "Connect to " + key.split("@")[0] + "?",
            f"Recheck {key}, switch and run {self.prefs['single']} downloads. The new VPN stays active on success.",
            ["use", "--switch", key, "--samples", str(self.prefs["single"])],
        )

    def batch(self):
        ids = sorted(self.selected)
        names = ", ".join(r["name"] for r in self.rows if r["id"] in ids)
        detail = (
            "The selected server stays connected on success."
            if len(ids) == 1
            else "VPNRank will try to restore your starting VPN afterward."
        )
        self.confirm(
            f"Compare {len(ids)} servers?" if len(ids) > 1 else "Test this server?",
            names
            + f"\n\n{self.prefs['samples']} samples each, up to {2 * self.prefs['samples'] * len(ids)} MB. "
            + detail,
            [
                "speed",
                *map(str, ids),
                "--switch",
                "--samples",
                str(self.prefs["samples"]),
            ],
        )

    def preferences(self, settings=False):
        d = Gtk.Dialog(
            title="Settings" if settings else "Find servers",
            transient_for=self.window,
            modal=True,
        )
        d.add_button("Cancel", Gtk.ResponseType.CANCEL)
        d.add_button(
            "Save settings" if settings else "Start checks", Gtk.ResponseType.OK
        )
        d.set_default_size(490, -1)
        outer = d.get_content_area()
        outer.set_border_width(18)
        col = box(True, 10)
        col.set_border_width(12)
        if settings:
            tabs = add(outer, Gtk.Notebook(), True)
            tabs.append_page(col, Gtk.Label(label="Scan defaults"))
            speed = box(True, 12)
            speed.set_border_width(16)
            tabs.append_page(speed, Gtk.Label(label="Speed tests"))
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
                    label="Checks use the regular network while your VPN stays connected. Completed results are saved automatically.",
                    wrap=True,
                    xalign=0,
                ),
            )

        def field(title):
            add(col, Gtk.Label(label=title, xalign=0))

        field("Which addresses should be checked?")
        mode = add(
            col,
            dropdown(
                [
                    "Skip addresses checked in the last hour",
                    "Only addresses never checked",
                    "Repeat all checks",
                ]
            ),
        )
        mode.set_active(self.prefs["mode"])
        field("Countries")
        region = add(col, Gtk.MenuButton())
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
        field("Simultaneous logins")
        workers = add(col, Gtk.SpinButton.new_with_range(1, 10, 1))
        workers.set_value(self.prefs["workers"])
        full = add(col, Gtk.CheckButton(label="Try additional UDP ports (slower)"))
        full.set_active(self.prefs["full"])

        def adjust(*_):
            full.set_sensitive(mode.get_active() != 1)
            if not full.get_sensitive():
                full.set_active(False)

        mode.connect("changed", adjust)
        adjust()
        d.show_all()
        if d.run() == Gtk.ResponseType.OK:
            prefs = {
                **self.prefs,
                "mode": mode.get_active(),
                "workers": workers.get_value_as_int(),
                "outside": outside.get_active(),
                "full": full.get_active(),
                "countries": [k for k, b in checks.items() if b.get_active()],
            }
            if settings:
                prefs.update({k: b.get_value_as_int() for k, b in controls.items()})
                temp = SETTINGS.with_suffix(".tmp")
                temp.write_text(json.dumps(prefs))
                temp.replace(SETTINGS)
                self.prefs = prefs
                self.status.set_text("Settings saved")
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
            transient_for=self.window,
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

    def launch(self, args):
        if self.proc:
            return
        self.progress.set_visible(args[0] == "scan")
        self.counts.set_text("Preparing server list…")
        self.bar.set_fraction(0)
        self.scan_total = 0
        self.log.get_buffer().set_text("")
        self.expander.set_expanded(True)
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
        if line.startswith("CATALOG"):
            match = re.search(r"(\d+) to check.*?(\d+) skipped", line)
            if match:
                self.scan_total, skipped = map(int, match.groups())
                self.counts.set_text(
                    f"{self.scan_total} to check   ·   {skipped} skipped"
                )
                if not self.scan_total:
                    self.bar.set_fraction(1)
        if line.startswith("PROGRESS"):
            match = re.search(r"(\d+)/(\d+)\s+(\d+) passed\s+([\d.]+)s", line)
            if match:
                done, total, hits = map(int, match.groups()[:3])
                self.bar.set_fraction(done / max(total, 1))
                self.counts.set_text(
                    f"{done} of {total} checked   ·   {total - done} remaining   ·   {hits} passed   ·   {ui_options.eta(done, total, float(match[4]))}"
                )
                if done % 10 and done != total:
                    return
        if line.startswith("PASS") and " ID " in line:
            self.reload()
        self.status.set_text(line)
        self.status.set_tooltip_text(line)
        buf = self.log.get_buffer()
        buf.insert(buf.get_end_iter(), line + "\n")
        self.log.scroll_to_iter(buf.get_end_iter(), 0, True, 0, 1)

    def finished(self, code, last):
        self.proc = None
        self.reload()
        self.poll()
        self.busy()
        msg = (
            "Stopped. Check the activity log."
            if self.cancelled
            else (last if code else "Finished. See activity log for details.")
        )
        if self.progress.get_visible() and (code or self.cancelled):
            self.counts.set_text(
                self.counts.get_text()
                .split("   ·   About")[0]
                .split("   ·   Estimating")[0]
                + "   ·   Stopped"
            )
        hint = ui_options.auth_hint(last)
        if hint:
            msg = hint
            dialog = Gtk.MessageDialog(
                transient_for=self.window,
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
        self.status.set_text(msg)
        self.status.set_tooltip_text(msg)

    def cancel(self):
        if self.proc and self.proc.poll() is None and not self.cancelled:
            self.cancelled = True
            self.proc.send_signal(signal.SIGINT)
            self.status.set_text("Stopping and cleaning up…")
            self.busy()

    def closing(self, *_):
        if self.proc:
            self.expander.set_expanded(True)
            self.status.set_text("Use Stop and wait for cleanup before closing.")
            return True
        return False


def theme():
    provider = Gtk.CssProvider()
    provider.load_from_path(str(ROOT / "dashboard.css"))
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def activate(app):
    win = app.get_active_window()
    if not win:
        theme()
        win = Gtk.ApplicationWindow(application=app)
        win.panel = Panel(win)
    win.present()


if __name__ == "__main__":
    app = Gtk.Application(
        application_id="local.vpnrank.Desktop", flags=Gio.ApplicationFlags.FLAGS_NONE
    )
    app.connect("activate", activate)
    sys.exit(app.run(sys.argv))
