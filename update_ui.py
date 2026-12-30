"""Desktop release notifications and user-confirmed updates."""

import json
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

import activity
import updates
from desktop_views import add, box, button, label, styled
from setup_dialog import note


class UpdateController:
    def __init__(self, panel, top, cache):
        self.panel = panel
        self.cache = cache
        self.target = updates.Target.running()
        self.job = None
        self.installed = False
        self.page = None
        self.message = ""
        self.latest = None
        self.checked = 0
        self.badge = add(
            top,
            button(
                "Update available", lambda: panel.preferences(True, show_updates=True)
            ),
        )
        self.badge.set_no_show_all(True)
        try:
            saved = json.loads(cache.read_text())
            updates.version(saved["latest"])
            checked = int(saved["checked"])
            if 0 < checked <= time.time():
                self.checked = checked
                self.latest = saved["latest"]
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            pass
        self.render()

    @property
    def available(self):
        return self.latest and updates.version(self.latest) > updates.version(
            updates.VERSION
        )

    def add_tab(self, tabs):
        self.page = styled(box(True, 12), "shell")
        self.page.set_border_width(16)
        tabs.append_page(self.page, Gtk.Label(label="Updates"))
        self.page.connect("destroy", self.detach)
        add(self.page, label(f"VPNRank {updates.VERSION}", "brand"))
        self.status = add(self.page, note(""))
        self.check = add(self.page, button("Check for updates", self.start))
        self.install = add(self.page, button("Install update", self.confirm, "accent"))
        self.install.set_no_show_all(True)
        self.daily = add(
            self.page, Gtk.CheckButton(label="Check GitHub daily while VPNRank is open")
        )
        self.daily.set_active(self.panel.prefs["daily_updates"])
        add(
            self.page,
            note(
                "Checks use your current internet connection. Downloads require your approval."
            ),
        )
        self.link = add(
            self.page,
            Gtk.LinkButton.new_with_label(updates.RELEASES, "View GitHub releases ↗"),
        )
        self.render()
        return self.daily

    def detach(self, page):
        if page == self.page:
            self.page = None

    def render(self):
        self.badge.set_visible(bool(self.available))
        self.badge.set_label(
            "Reopen to update" if self.installed else "Update available"
        )
        if self.page is None:
            return
        blocked = self.panel.proc or self.panel.updating_catalog or self.panel.wizard
        self.check.set_sensitive(not self.job and not self.installed)
        self.install.set_sensitive(not self.job and not blocked)
        self.install.set_visible(
            bool(self.available and self.target and not self.installed)
        )
        text = self.message
        if self.installed:
            text = f"Version {self.latest} is installed. Quit VPNRank completely and reopen it to use the update."
        elif self.job == "install":
            text = f"Downloading and verifying version {self.latest}…"
        elif self.job:
            text = "Checking GitHub for a stable release…"
        elif self.available:
            text = f"Version {self.latest} is available."
            self.install.set_label(f"Install version {self.latest}")
            if not self.target:
                text += " Download the AppImage from GitHub. This copy cannot update itself."
            elif blocked:
                text += " Wait for the current task to finish before installing."
            if self.message:
                text += " " + self.message
        elif not text and self.latest:
            text = (
                "You're up to date."
                if self.latest == updates.VERSION
                else f"Your build is newer than the latest release ({self.latest})."
            )
        self.status.set_text(text or "Check for a new stable release on GitHub.")

    def maybe_check(self):
        if (
            self.panel.prefs["daily_updates"]
            and not self.panel.loading
            and not self.panel.proc
            and not self.panel.wizard
            and not self.panel.updating_catalog
            and not self.panel.needs_setup
            and time.time() - self.checked >= 86400
        ):
            self.start()

    def confirm(self):
        if self.job or not self.target or not self.available or self.installed:
            return
        prompt = Gtk.MessageDialog(
            transient_for=self.page.get_toplevel(),
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.CANCEL,
            text=f"Install VPNRank {self.latest}?",
        )
        prompt.format_secondary_text(
            "VPNRank will download the AppImage from GitHub, verify its SHA-256 digest and replace this file:"
            f"\n\n{self.target.path}\n\nYour settings and VPN connection stay in place. The new version starts next time you open the app."
        )
        prompt.add_button("Download and install", Gtk.ResponseType.OK)
        answer = prompt.run()
        prompt.destroy()
        if answer == Gtk.ResponseType.OK:
            self.start(install=True)

    def start(self, install=False):
        if self.job or self.installed or self.panel.closed:
            return
        if install and (
            self.panel.proc
            or self.panel.updating_catalog
            or self.panel.wizard
            or not self.target
            or not self.available
        ):
            return
        self.job = "install" if install else "check"
        self.message = ""
        self.render()
        threading.Thread(
            target=self.worker, args=(self.latest if install else None,), daemon=True
        ).start()

    def worker(self, number):
        try:
            if number:
                self.target.install(number)
            else:
                number = updates.latest().number
        except (RuntimeError, OSError, ValueError) as exc:
            GLib.idle_add(self.finish, None, str(exc))
        else:
            GLib.idle_add(self.finish, number, "")

    def finish(self, number, error):
        if self.panel.closed:
            return
        installing = self.job == "install"
        self.job = None
        self.message = error
        if not installing:
            self.checked = int(time.time())
        if number:
            self.latest = number
            self.installed = installing
            try:
                self.cache.write_text(
                    json.dumps({"latest": number, "checked": self.checked})
                )
            except OSError:
                pass
        if error or self.available:
            detail = error or (
                f"Version {number} installed. Quit and reopen VPNRank."
                if installing
                else f"Version {number} available in Settings → Updates."
            )
            self.panel.record(
                activity.Event("warning" if error else "info", "Update", detail)
            )
        self.render()
