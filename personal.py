"""Saved NetworkManager VPNs and private, per-device exports."""

import json
import os
import re
import stat
import subprocess
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

PROFILES = Path.home() / ".local/share/vpnrank/profiles"
SUFFIXES = {".ovpn": "OpenVPN", ".conf": "WireGuard"}


def saved():
    """Only offer persistent VPN connections. Never read NetworkManager secrets."""
    text = subprocess.check_output(
        ["nmcli", "-t", "-f", "UUID,TYPE,NAME,FILENAME", "connection", "show"],
        text=True,
        timeout=5,
    )
    result = {}
    for line in text.splitlines():
        parts = re.split(r"(?<!\\):", line, maxsplit=3)
        if len(parts) != 4:
            continue
        uid, kind, name, filename = parts
        if kind not in ("vpn", "wireguard") or name.startswith("VPNRank-"):
            continue
        if not filename.startswith("/") or filename.startswith("/run/"):
            continue
        result[uid] = (name.replace(r"\:", ":"), kind)
    return result


def profiles():
    if not PROFILES.is_dir() or PROFILES.is_symlink():
        return []
    return sorted(
        (
            path
            for path in PROFILES.iterdir()
            if path.suffix in SUFFIXES
            and not path.name.startswith(".")
            and path.is_file()
            and not path.is_symlink()
        ),
        key=lambda p: (p.stem.casefold(), p.suffix),
    )


def read_profile(path):
    """Read only owner-private, bounded regular files inside the profile folder."""
    if path.parent != PROFILES or path.suffix not in SUFFIXES or PROFILES.is_symlink():
        raise ValueError("Unknown device profile.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Profile must be private to your Linux user (mode 600).")
        data = stream.read(128 * 1024 + 1)
    if not data or len(data) > 128 * 1024:
        raise ValueError("Empty or oversized VPN profile.")
    if path.suffix == ".conf":
        if (
            not all(
                re.search(rb"(?m)^\s*" + token + rb"\s*=", data)
                for token in (b"PrivateKey", b"PublicKey", b"Endpoint")
            )
            or b"[Peer]" not in data
            or b"[Interface]" not in data
        ):
            raise ValueError("Expected a WireGuard client profile.")
    elif b"<cert>" not in data or b"<key>" not in data:
        raise ValueError(
            "Use an OpenVPN profile with embedded device certificate and key."
        )
    return data


def expires(payload):
    """Only send the public client certificate to openssl."""
    cert = payload.split(b"<cert>", 1)[1].split(b"</cert>", 1)[0]
    result = subprocess.check_output(
        ["openssl", "x509", "-noout", "-enddate"],
        input=cert,
        stderr=subprocess.DEVNULL,
        timeout=3,
    )
    date = parsedate_to_datetime(result.decode("ascii").strip().split("=", 1)[1])
    prefix = "Expired " if date < datetime.now(date.tzinfo) else "Expires "
    return prefix + date.date().isoformat()


def tunnel_stats():
    """Counters on the current IPv4 route, never on the underlying Ethernet link."""

    def ip(*args):
        return json.loads(subprocess.check_output(["ip", "-j", *args], timeout=3))[0]

    try:
        dev = ip("-4", "route", "get", "1.1.1.1")["dev"]
        link = ip("-s", "-d", "link", "show", "dev", dev)
        if link.get("linkinfo", {}).get("info_kind") not in ("tun", "wireguard"):
            return "No default VPN route detected"
        counters = link["stats64"]
        rx, tx = (counters[direction]["bytes"] / 1048576 for direction in ("rx", "tx"))
        return f"{dev}   ·   Received {rx:.1f} MiB   ·   Sent {tx:.1f} MiB"
    except (
        KeyError,
        IndexError,
        ValueError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ):
        return "VPN counters unavailable"
