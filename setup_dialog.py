"""OpenVPN login status and setup for the desktop application."""

import json
import threading

import dbus
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk

import provision
from desktop_views import add, box, button, dropdown, label, logo, styled


def note(text):
    widget = styled(Gtk.Label(label=text, xalign=0, wrap=True), "small")
    widget.set_max_width_chars(52)
    return widget


def connection_settings(page, dialog, needs_setup, backend_factory):
    """Display the login source separately from the server catalog."""
    styled(page, "shell")
    setup = None
    if provision.SETUP.is_file() and not needs_setup:
        try:
            setup = json.loads(provision.SETUP.read_text())
            source = f"{setup['Source']} · {'Paid' if setup['MaxTier'] else 'Free'}"
            identifier = setup["Profile"]
        except (ValueError, KeyError, TypeError, OSError):
            needs_setup = True
    if needs_setup:
        add(page, note("OpenVPN setup required."))
        return add(page, button("Set up OpenVPN", lambda: dialog.response(101)))

    add(page, label("Proton OpenVPN login", "city"))
    status = add(
        page,
        note(
            "Checking desktop keyring…"
            if setup
            else "Managed by NetworkManager · ch-uk-02.protonvpn.udp"
        ),
    )
    add(
        page,
        note(
            "Find servers, Test selected and Connect use this login. Refresh only reads the server list."
        ),
    )
    check = add(page, button("Check saved login", lambda: check_login(False)))
    add(
        page,
        note(
            "This checks local access only. Use Find servers to see which servers accept the login."
        ),
    )
    add(page, Gtk.Separator())
    add(page, note("Server list · " + (source if setup else "Proton cache")))
    configure = add(
        page,
        button(
            "Change OpenVPN setup" if setup else "Set up a separate VPNRank login",
            lambda: dialog.response(101),
        ),
    )
    if not setup:
        add(
            page,
            note(
                "You can keep using NetworkManager. Separate setup leaves the original profile untouched."
            ),
        )

    def finish(message):
        if status.get_parent() is not None:
            status.set_text(message)
            if message.startswith("✓"):
                styled(status, "green")
            check.set_sensitive(True)

    def worker(metadata):
        try:
            if metadata:
                state = provision.keyring(identifier, "status")
                message = {
                    "saved": "✓  Login saved in your desktop keyring",
                    "locked": "Login saved · Desktop keyring locked",
                    "missing": "Login missing from keyring. Change OpenVPN setup to save it again.",
                }[state]
            else:
                backend = backend_factory()
                source_name = (
                    "desktop keyring" if backend.standalone else "NetworkManager"
                )
                if not backend.saved_password():
                    raise RuntimeError("Login unavailable")
                message = f"✓  Saved login available from {source_name}"
        except (RuntimeError, OSError, ValueError, KeyError, dbus.DBusException):
            message = (
                "Could not check the keyring. Try Check saved login."
                if metadata
                else "Login unavailable. Unlock your keyring or check your OpenVPN setup."
            )
        GLib.idle_add(finish, message)

    def check_login(metadata):
        check.set_sensitive(False)
        status.get_style_context().remove_class("green")
        status.set_text("Checking saved login…")
        threading.Thread(target=worker, args=(metadata,), daemon=True).start()

    if setup:
        check_login(True)
    return configure


class Wizard:
    def __init__(self, parent, configured=False):
        self.detected = provision.detect_profile()
        self.saved = None
        self.saved_tier = None
        self.original = self.detected
        legacy = configured and not provision.SETUP.is_file()
        if configured and not legacy:
            try:
                previous = json.loads(provision.SETUP.read_text())
                location = provision.folder(previous)
                self.saved_tier = (
                    None if previous.get("AutoPlan") else previous["MaxTier"]
                )
                self.original = (
                    (location / "ca.crt").read_text().strip(),
                    (location / "tls.key").read_text().strip(),
                    previous["Remotes"],
                )
                self.saved = previous
            except (OSError, ValueError, KeyError, TypeError):
                pass
        self.profile = self.original
        title = "OpenVPN settings" if self.saved else "Set up VPNRank"
        self.dialog = Gtk.Dialog(
            title=title,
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
        add(top, label(title, "brand"), True)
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
        if self.saved and self.detected:
            add(
                first,
                button(
                    "Use detected Proton settings",
                    lambda: self.show_login(self.detected),
                ),
            )
        second = box(True, 9)
        self.pages.add_named(second, "login")
        self.source = add(second, label("", "city green"))

        if self.saved:
            add(
                second,
                note(
                    "Keep your keyring login or replace it below. Saved credentials stay hidden."
                ),
            )
        self.change = Gtk.CheckButton(label="Replace saved login")
        if self.saved:
            add(second, self.change)
        fields = add(second, box(True, 8))
        add(
            fields,
            note(
                "Enter a new OpenVPN login. Cancel keeps the existing login."
                if self.saved
                else "You currently use NetworkManager. Enter your Proton OpenVPN login only to set up a separate keyring entry."
                if legacy
                else "Use your Proton OpenVPN username and password for server checks and connections. VPNRank saves both in your desktop keyring."
            ),
        )
        add(
            fields,
            Gtk.LinkButton.new_with_label(
                "https://account.protonvpn.com/account", "Open Proton account ↗"
            ),
        )
        self.user = add(fields, Gtk.Entry(placeholder_text="OpenVPN username"))
        self.password = add(
            fields, Gtk.Entry(placeholder_text="OpenVPN password", visibility=False)
        )
        self.password.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        reveal = add(fields, Gtk.CheckButton(label="Show password"))
        reveal.connect(
            "toggled", lambda check: self.password.set_visibility(check.get_active())
        )
        if self.saved:
            fields.show_all()
            fields.hide()
            fields.set_no_show_all(True)

            def toggle(check):
                reveal.set_active(False)
                fields.set_visible(check.get_active())
                self.message.set_text("")
                if check.get_active():
                    self.user.grab_focus()
                else:
                    self.user.set_text("")
                    self.password.set_text("")

            self.change.connect("toggled", toggle)
        self.plan = add(second, dropdown([]))
        self.online = add(
            second,
            Gtk.CheckButton(label="Download Gluetun’s public server list from GitHub"),
        )
        self.online.set_active(self.saved["Online"] if self.saved else True)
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
        if self.original:
            self.show_login(self.original)
            if self.saved:
                self.plan.set_active_id(
                    {None: "auto", 0: "free", 2: "paid"}[self.saved_tier]
                )
        else:
            self.go_back()

    def destroyed(self, *_):
        self.closed = True

    def show_login(self, profile):
        self.profile = profile
        automatic = not profile[2]
        original = profile is self.original
        selected = self.plan.get_active_id()
        self.plan.remove_all()
        if automatic:
            self.plan.append("auto", "Automatic plan · Free if unknown")
        self.plan.append("free", "Free servers")
        self.plan.append("paid", "Paid plan · include Plus servers")
        if not selected or not self.plan.set_active_id(selected):
            self.plan.set_active(0)
        self.pages.set_visible_child_name("login")
        self.step.set_text("" if original else "2 / 2")
        self.source.set_text(
            "✓  Using saved OpenVPN settings"
            if self.saved and original
            else "✓  Proton OpenVPN settings detected"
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
        self.back.set_label("Import .ovpn instead" if original else "Back")
        self.back.show()
        self.next.set_label("Save changes" if self.saved else "Finish setup")
        self.message.set_text("")
        if not self.saved or self.change.get_active():
            self.user.grab_focus()

    def go_back(self):
        if self.pages.get_visible_child_name() == "file" and self.original:
            self.show_login(self.original)
            return
        self.pages.set_visible_child_name("file")
        self.step.set_text("1 / 2")
        self.back.set_visible(bool(self.original))
        self.back.set_label(
            "Use saved settings" if self.saved else "Use detected settings"
        )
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
            user = password = None
            if not self.saved or self.change.get_active():
                user = self.user.get_text().strip()
                password = self.password.get_text()
                provision.validate(user, password)
            tier = {"auto": None, "free": 0, "paid": 2}[self.plan.get_active_id()]
        except (ValueError, OSError) as exc:
            self.message.set_text(str(exc))
            return
        online = self.online.get_active()
        self.login_only = bool(
            self.saved
            and self.profile is self.original
            and tier == self.saved_tier
            and online == self.saved["Online"]
        )
        if self.login_only and user is None:
            self.dialog.response(Gtk.ResponseType.CANCEL)
            return
        self.busy(True)
        self.message.set_text(
            "Saving OpenVPN login…"
            if self.login_only
            else "Preparing the server list and desktop keyring…"
        )
        threading.Thread(
            target=self.save,
            args=(user, password, tier, online),
            daemon=True,
        ).start()

    def busy(self, running):
        self.running = running
        for w in (self.pages, self.cancel, self.back, self.next):
            w.set_sensitive(not running)

    def save(self, user, password, tier, online):
        try:
            if self.login_only:
                provision.keyring(self.saved["Profile"], "store", (user, password))
                data = self.saved
            else:
                if self.saved and user is None:
                    user, password = provision.keyring(self.saved["Profile"], "read")
                data = provision.install(self.profile, user, password, tier, online)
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
            if imported and data["Online"] and not self.login_only
            else ""
        )
        plan = "Paid" if data["MaxTier"] else "Free"
        self.message.set_text(
            f"OpenVPN login saved in the desktop keyring. {detail}{data['Source']} · {plan} · {count} server entries. Select Find servers to check your login. Your connection is unchanged."
        )
        self.next.set_label("Open dashboard")

    def run(self):
        self.dialog.show_all()
        try:
            self.dialog.run()
            return self.data
        finally:
            self.dialog.destroy()
