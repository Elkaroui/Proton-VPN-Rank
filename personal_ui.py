"""Personal VPN page. Private keys never enter Activity or the Proton catalog."""

import subprocess
import threading

from gi.repository import GdkPixbuf, GLib, Gtk

import export_dialog
import mobile_profile
import personal
from desktop_views import add, box, button, label, styled


def show_code(parent, path):
    # QR contains the device key. Keep it in memory and close after one minute.
    payload = personal.read_profile(path).decode("ascii")
    if path.suffix != ".conf":
        raise ValueError("Use the WireGuard profile for QR import.")
    loader = GdkPixbuf.PixbufLoader.new_with_type("png")
    loader.write(mobile_profile.qr_png(payload))
    loader.close()
    dialog = Gtk.Dialog(
        title="Private WireGuard QR",
        transient_for=parent,
        modal=True,
        destroy_with_parent=True,
    )
    dialog.add_button("Hide now", Gtk.ResponseType.CLOSE)
    content = add(dialog.get_content_area(), styled(box(True, 6), "shell"))
    content.set_border_width(10)
    add(content, label(path.stem, "city"))
    pix = loader.get_pixbuf()
    if pix.get_width() > 300:
        pix = pix.scale_simple(
            pix.get_width() // 2, pix.get_height() // 2, GdkPixbuf.InterpType.NEAREST
        )
    add(content, Gtk.Image.new_from_pixbuf(pix))
    add(
        content,
        label("Scan with WireGuard · Contains a private key · Closes in 60s", "small"),
    )
    timer = GLib.timeout_add_seconds(
        60, lambda: dialog.response(Gtk.ResponseType.CLOSE)
    )
    dialog.show_all()
    try:
        dialog.run()
    finally:
        if GLib.MainContext.default().find_source_by_id(timer):
            GLib.source_remove(timer)
        dialog.destroy()


class PersonalPage:
    def __init__(self, panel):
        self.panel = panel
        self.loading = False
        self.actions = {}
        self.widget = box(True, 8)
        head = add(self.widget, box())
        add(head, label("Saved on this computer", "city"), True)
        add(head, button("Reload profiles", self.load))
        self.note = add(self.widget, label("NetworkManager connections", "small"))
        scroller = add(self.widget, Gtk.ScrolledWindow(), True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listing = box(True, 9)
        scroller.add(self.listing)

    def load(self):
        if self.loading:
            return
        self.loading = True
        self.note.set_text("Reading local profiles…")

        def read():
            entries = []
            saved = {}
            error = ""
            try:
                saved = personal.saved()
                for path in personal.profiles():
                    try:
                        payload = personal.read_profile(path)
                        detail = (
                            personal.expires(payload)
                            if path.suffix == ".ovpn"
                            else "Scan in the WireGuard app"
                        )
                    except (
                        ValueError,
                        IndexError,
                        OSError,
                        subprocess.SubprocessError,
                    ):
                        entries.append(
                            (
                                path,
                                "Check file format and owner-only permissions",
                                False,
                            )
                        )
                    else:
                        entries.append((path, detail, True))
            except (OSError, subprocess.SubprocessError):
                error = "Could not load profiles. Check NetworkManager and reload."
            GLib.idle_add(self.display, saved, entries, error)

        threading.Thread(target=read, daemon=True).start()

    def display(self, saved, entries, error):
        self.loading = False
        if self.panel.closed:
            return
        for row in self.listing.get_children():
            row.destroy()
        self.actions.clear()
        self.note.set_text(
            error
            or "Connect using NetworkManager. Use Test speed above to measure the active tunnel."
        )
        template = self.panel.template
        for uid, (name, kind) in sorted(
            saved.items(), key=lambda pair: pair[1][0].casefold()
        ):
            if name == template:
                continue
            row = add(self.listing, styled(box(), "head"))
            add(row, label(name, "city"), True)
            add(row, label("WireGuard" if kind == "wireguard" else "VPN", "small"))
            self.actions[uid] = add(
                row, button("Connect", lambda u=uid, n=name: self.connect(u, n))
            )
        if not self.actions:
            add(
                self.listing,
                label(
                    "Import a trusted profile in the Linux network menu, then reload.",
                    "small",
                ),
            )
        add(self.listing, Gtk.Separator())
        add(self.listing, label("Device profiles", "city"))
        add(
            self.listing,
            label(
                "Each file or QR contains a private key. Transfer only to its assigned device.",
                "partial",
            ),
        )
        if not entries:
            add(
                self.listing,
                label(
                    "Private .ovpn and .conf files in ~/.local/share/vpnrank/profiles appear here.",
                    "small",
                ),
            )
        for path, detail, ok in entries:
            row = add(self.listing, styled(box(), "head"))
            identity = add(row, box(True, 2), True)
            add(
                identity,
                label(path.stem + "  ·  " + personal.SUFFIXES[path.suffix], "city"),
            )
            add(identity, label(detail, "small"))
            if ok:
                if path.suffix == ".conf":
                    add(
                        row,
                        button("Show private QR", lambda p=path: self.export(p, True)),
                    )
                add(
                    row,
                    button("Save " + path.suffix, lambda p=path: self.export(p, False)),
                )
        self.listing.show_all()
        self.update()

    def update(self):
        for uid, action in self.actions.items():
            current = self.panel.personal_uuid == uid
            action.set_label("Connected" if current else "Connect")
            action.set_sensitive(
                not current and not self.panel.proc and not self.panel.failure
            )

    def export(self, path, qr):
        try:
            if qr:
                show_code(self.panel.active_window(), path)
            else:
                export_dialog.save_as(
                    self.panel.active_window(),
                    path.name,
                    personal.read_profile(path),
                    self.note,
                )
        except (
            ValueError,
            OSError,
            RuntimeError,
            subprocess.SubprocessError,
            GLib.Error,
        ):
            self.note.set_text(
                "Could not open the private profile. Check permissions and qrencode."
            )

    def connect(self, uid, name):
        p = self.panel
        args = ["personal", "--uuid", uid, "--switch"]
        previous = p.personal_uuid or p.uuid
        if previous:
            args.extend(["--previous", previous])
        detail = "NetworkManager will connect and run a 2 MB test download."
        if previous:
            detail += f" This will disconnect {p.current}. If the test fails, VPNRank will try to reconnect it."
        p.confirm(f"Connect to {name}?", detail, args)
