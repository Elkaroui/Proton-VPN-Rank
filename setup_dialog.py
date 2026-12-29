"""First-run OpenVPN setup for the desktop application."""

import threading

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

import provision
from desktop_views import add, box, button, dropdown, label, logo, styled


def note(text):
    widget = styled(Gtk.Label(label=text, xalign=0, wrap=True), "small")
    widget.set_max_width_chars(52)
    return widget


class Wizard:
    def __init__(self, parent):
        self.detected = provision.detect_profile()
        self.profile = self.detected
        self.dialog = Gtk.Dialog(
            title="Set up VPNRank",
            transient_for=parent,
            modal=True,
            destroy_with_parent=True,
        )
        self.dialog.set_default_size(470, -1)
        self.dialog.set_size_request(460, -1)
        self.dialog.set_resizable(False)
        content = add(
            self.dialog.get_content_area(), styled(box(True, 14), "shell"), True
        )
        content.set_border_width(22)
        top = add(content, box())
        add(top, logo(32))
        add(top, label("Set up VPNRank", "brand"), True)
        self.step = add(top, label("1 / 2", "caption"))
        self.pages = add(content, Gtk.Stack(), True)
        self.pages.set_homogeneous(False)
        first = box(True, 10)
        self.pages.add_named(first, "file")
        add(first, label("Choose an OpenVPN profile", "city"))
        add(
            first,
            note(
                "No active VPN or Proton desktop app is required. Download a Linux UDP .ovpn file from Proton or use a VPNRank export. Any supported country works."
            ),
        )
        add(
            first,
            Gtk.LinkButton.new_with_label(
                "https://protonvpn.com/support/vpn-config-download",
                "How to get your Proton profile ↗",
            ),
        )
        self.file = add(
            first,
            Gtk.FileChooserButton.new(
                "Choose a Proton UDP profile", Gtk.FileChooserAction.OPEN
            ),
        )
        types = Gtk.FileFilter()
        types.set_name("OpenVPN profiles")
        types.add_pattern("*.ovpn")
        types.add_pattern("*.OVPN")
        self.file.add_filter(types)
        add(
            first,
            note(
                "VPNRank copies the CA certificate, TLS key and server addresses. It ignores scripts and never runs the imported file."
            ),
        )
        second = box(True, 9)
        self.pages.add_named(second, "login")
        self.source = add(second, label("", "city green"))

        add(
            second,
            note(
                "Enter your separate OpenVPN username and password. VPNRank saves both in your desktop keyring."
            ),
        )
        add(
            second,
            Gtk.LinkButton.new_with_label(
                "https://account.protonvpn.com/account", "Open Proton account ↗"
            ),
        )
        self.user = add(second, Gtk.Entry(placeholder_text="OpenVPN username"))
        self.password = add(
            second, Gtk.Entry(placeholder_text="OpenVPN password", visibility=False)
        )
        self.password.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        reveal = add(second, Gtk.CheckButton(label="Show password"))
        reveal.connect(
            "toggled", lambda check: self.password.set_visibility(check.get_active())
        )
        self.plan = add(second, dropdown([]))
        self.online = add(
            second,
            Gtk.CheckButton(label="Download Gluetun’s public server list from GitHub"),
        )
        self.online.set_active(True)
        self.catalog_note = add(second, note(""))
        self.message = add(content, note(""))
        buttons = add(content, box())
        self.cancel = add(
            buttons,
            button("Cancel", lambda: self.dialog.response(Gtk.ResponseType.CANCEL)),
        )
        add(buttons, box(), True)
        self.back = add(buttons, button("Back", self.go_back))
        self.next = add(buttons, button("Continue", self.advance, "accent"))
        self.back.set_no_show_all(True)
        self.running = False
        self.closed = False
        self.data = None
        self.dialog.connect("delete-event", lambda *_: self.running)
        self.dialog.connect("destroy", self.destroyed)
        self.pages.show_all()
        if self.detected:
            self.show_login(self.detected)
        else:
            self.go_back()

    def destroyed(self, *_):
        self.closed = True

    def show_login(self, profile):
        self.profile = profile
        automatic = profile is self.detected
        selected = self.plan.get_active_id()
        self.plan.remove_all()
        if automatic:
            self.plan.append("auto", "Automatic plan · Free if unknown")
        self.plan.append("free", "Free servers")
        self.plan.append("paid", "Paid plan · include Plus servers")
        if not selected or not self.plan.set_active_id(selected):
            self.plan.set_active(0)
        self.pages.set_visible_child_name("login")
        self.step.set_text("" if automatic else "2 / 2")
        self.source.set_text(
            "✓  Proton OpenVPN settings detected"
            if automatic
            else "✓  OpenVPN profile imported"
        )
        self.online.set_label(
            "Allow Gluetun’s server list from GitHub as a fallback"
            if automatic
            else "Download Gluetun’s public server list from GitHub"
        )
        self.catalog_note.set_text(
            "VPNRank prefers Proton’s local server list. If your plan isn’t cached, select Paid to include Plus servers. No credentials go to GitHub."
            if automatic
            else "If offline or unchecked, VPNRank uses the addresses in your file. No credentials go to GitHub."
        )
        self.back.set_label("Import .ovpn instead" if automatic else "Back")
        self.back.show()
        self.next.set_label("Finish setup")
        self.message.set_text("")
        self.user.grab_focus()

    def go_back(self):
        if self.pages.get_visible_child_name() == "file" and self.detected:
            self.show_login(self.detected)
            return
        self.pages.set_visible_child_name("file")
        self.step.set_text("1 / 2")
        self.back.set_visible(bool(self.detected))
        self.back.set_label("Use detected settings")
        self.next.set_label("Continue")
        self.message.set_text("")

    def advance(self):
        if self.data:
            self.dialog.response(Gtk.ResponseType.OK)
            return
        try:
            if self.pages.get_visible_child_name() == "file":
                path = self.file.get_filename()
                if not path:
                    raise ValueError("Choose a .ovpn file to continue.")
                self.show_login(provision.read_profile(path))
                return
            user = self.user.get_text().strip()
            password = self.password.get_text()
            provision.validate(user, password)
            tier = {"auto": None, "free": 0, "paid": 2}[self.plan.get_active_id()]
        except (ValueError, OSError) as exc:
            self.message.set_text(str(exc))
            return
        self.busy(True)
        self.message.set_text("Preparing the server list and desktop keyring…")
        threading.Thread(
            target=self.save,
            args=(
                user,
                password,
                tier,
                self.online.get_active(),
            ),
            daemon=True,
        ).start()

    def busy(self, running):
        self.running = running
        for w in (self.pages, self.cancel, self.back, self.next):
            w.set_sensitive(not running)

    def save(self, *args):
        try:
            data = provision.install(self.profile, *args)
        except (RuntimeError, OSError, ValueError) as exc:
            GLib.idle_add(self.complete, None, str(exc))
        else:
            GLib.idle_add(self.complete, data, "")

    def complete(self, data, error):
        if self.closed:
            return
        self.busy(False)
        if error:
            self.message.set_text(error)
            return
        self.data = data
        self.password.set_text("")
        self.user.set_text("")
        self.pages.hide()
        self.cancel.hide()
        self.back.hide()
        self.step.set_text("SAVED")
        imported = data["Source"] == "Imported profile"
        count = len(data["Remotes"]) if imported else len(data["LogicalServers"])
        detail = (
            "Gluetun was unreachable. Click Refresh later to retry. "
            if imported and data["Online"]
            else ""
        )
        plan = "Paid" if data["MaxTier"] else "Free"
        self.message.set_text(
            f"{detail}{data['Source']} · {plan} · {count} server entries. Select Find servers to check your login. Your connection is unchanged."
        )
        self.next.set_label("Open dashboard")

    def run(self):
        self.dialog.show_all()
        try:
            self.dialog.run()
            return self.data
        finally:
            self.dialog.destroy()
