"""Save a portable profile or explicitly share it with a phone."""

import math
import subprocess
import time
from pathlib import Path

import dbus
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GdkPixbuf, GLib, Gtk

import mobile_profile
from desktop_views import add, box, button, dropdown, label, styled


def paragraph(text):
    item = styled(Gtk.Label(label=text, xalign=0, wrap=True), "small")
    item.set_max_width_chars(58)
    return item


def show(parent, key, backend):
    dialog = Gtk.Dialog(
        title="Export OpenVPN",
        transient_for=parent,
        modal=True,
        destroy_with_parent=True,
    )
    dialog.add_button("Close", Gtk.ResponseType.CLOSE)
    content = add(dialog.get_content_area(), styled(box(True, 12), "shell"), True)
    content.set_border_width(20)
    add(content, label("OPENVPN   ·   UDP", "caption green"))
    add(content, label(key.split("@")[0], "location"))
    add(
        content,
        label(
            key.partition("@")[2] or "Original Swiss profile · multiple addresses",
            "small",
        ),
    )
    try:
        filename, payload = mobile_profile.profile(backend(), key)
    except (OSError, KeyError, ValueError, RuntimeError, dbus.DBusException) as exc:
        add(content, paragraph(f"Cannot export this server. {exc}"))
    else:
        add(
            content,
            paragraph(
                "Import this file in OpenVPN Connect. Use your separate Proton OpenVPN username and password. Neither is included in the file."
            ),
        )
        result = paragraph("")
        add(
            content,
            button(
                "Save .ovpn",
                lambda: save_as(dialog, filename, payload, result),
                "accent",
            ),
        )
        add(content, result)
        add(content, Gtk.Separator())
        add(content, label("Send to phone", "city"))
        add(
            content,
            paragraph(
                "Use only on a trusted home network. The phone must be on the same LAN. The temporary HTTP link is unencrypted and includes the profile’s TLS key."
            ),
        )
        try:
            adapters = list(mobile_profile.networks())
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            adapters = []
        if adapters:
            choices = add(
                content,
                dropdown([f"{name}   ·   {iface.ip}" for name, iface in adapters]),
            )
            add(
                content,
                button(
                    "Show QR code for 2 minutes",
                    lambda: share(
                        dialog,
                        adapters[choices.get_active()][1],
                        filename,
                        payload,
                        result,
                    ),
                ),
            )
        else:
            add(
                content,
                paragraph(
                    "No private Wi-Fi or Ethernet address found. Save the file and transfer it privately."
                ),
            )
    dialog.show_all()
    try:
        dialog.run()
    finally:
        dialog.destroy()


def save_as(parent, filename, payload, result):
    chooser = Gtk.FileChooserDialog(
        title="Save VPN profile",
        transient_for=parent,
        action=Gtk.FileChooserAction.SAVE,
        modal=True,
        destroy_with_parent=True,
    )
    chooser.add_buttons("Cancel", Gtk.ResponseType.CANCEL, "Save", Gtk.ResponseType.OK)
    chooser.set_do_overwrite_confirmation(True)
    chooser.set_local_only(True)
    folder = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
    if folder and Path(folder).is_dir():
        chooser.set_current_folder(folder)
    chooser.set_current_name(filename)
    try:
        while chooser.run() == Gtk.ResponseType.OK:
            path = Path(chooser.get_filename())
            suffix = Path(filename).suffix
            if not path.name.lower().endswith(suffix):
                chooser.set_current_name(path.name + suffix)
                continue
            mobile_profile.save(path, payload)
            result.set_text(f"Saved {path.name}. Keep this file private.")
            break
    except OSError as exc:
        result.set_text(f"Could not save file. {exc}")
    finally:
        chooser.destroy()


def share(parent, interface, filename, payload, result):
    try:
        transfer = mobile_profile.Transfer(interface, filename, payload)
    except (OSError, ValueError) as exc:
        result.set_text(f"Cannot start phone transfer. {exc}")
        return
    try:
        loader = GdkPixbuf.PixbufLoader.new_with_type("png")
        loader.write(mobile_profile.qr_png(transfer.url))
        loader.close()
    except (OSError, RuntimeError, subprocess.SubprocessError, GLib.Error) as exc:
        transfer.server_close()
        result.set_text(
            str(exc)
            if isinstance(exc, RuntimeError)
            else "Could not create QR code. Use Save .ovpn."
        )
        return
    dialog = Gtk.Dialog(
        title="Scan with your phone camera",
        transient_for=parent,
        modal=True,
        destroy_with_parent=True,
    )
    dialog.add_button("Stop sharing", Gtk.ResponseType.CLOSE)
    content = add(dialog.get_content_area(), styled(box(True, 10), "shell"), True)
    content.set_border_width(18)
    add(content, label(filename, "city"))
    add(content, Gtk.Image.new_from_pixbuf(loader.get_pixbuf()))
    countdown = add(content, label("", "green"))
    add(
        content,
        paragraph(
            "Scan with your camera and tap Download .ovpn. Import the file in OpenVPN Connect. Never enter credentials on the download page."
        ),
    )
    add(
        content,
        paragraph(
            "If the page won’t open, local network access may be blocked. Use Save .ovpn instead."
        ),
    )

    def tick():
        seconds = max(0, math.ceil(transfer.deadline - time.monotonic()))
        if transfer.sent.is_set() or not seconds:
            dialog.response(Gtk.ResponseType.CLOSE)
        countdown.set_text(
            f"One download   ·   {seconds // 60}:{seconds % 60:02d} left"
        )
        return True

    transfer.start()
    timer = GLib.timeout_add(250, tick)
    try:
        tick()
        dialog.show_all()
        dialog.run()
    finally:
        GLib.source_remove(timer)
        transfer.stopped.set()
        dialog.destroy()
    result.set_text(
        "File sent. Import it in OpenVPN Connect."
        if transfer.sent.is_set()
        else "Sharing stopped. The link is no longer available."
    )
