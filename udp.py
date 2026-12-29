"""Temporary user-only NetworkManager OpenVPN profiles."""

import getpass
import ipaddress
import json
import os
import pwd
import subprocess
import sys
import uuid
from contextlib import contextmanager

import dbus

CONTROL = "CH-UK#2"
SWISS = "62.169.136.133:4569"
NM = "org.freedesktop.NetworkManager"
SETTINGS = "/org/freedesktop/NetworkManager/Settings"


class UDP:
    control_remote = SWISS

    def __init__(self, template, cache):
        self.bus = dbus.SystemBus()
        self.manager = dbus.Interface(
            self.bus.get_object(NM, SETTINGS), NM + ".Settings"
        )
        for path in self.manager.ListConnections():
            cfg = self.profile(path).GetSettings()
            if cfg["connection"]["id"] == template:
                self.template = self.profile(path)
                self.cfg = cfg
                break
        else:
            raise RuntimeError(f"Import the Proton OpenVPN UDP profile as {template} in NetworkManager.")
        vpn = self.cfg["vpn"]
        data = vpn["data"]
        if (
            vpn["service-type"] != NM + ".openvpn"
            or data.get("remote-cert-tls") != "server"
            or not all(data.get(k) for k in ("ca", "tls-crypt", "username"))
            or data.get("proto-tcp") == "yes"
        ):
            raise RuntimeError(
                "Expected Proton UDP template with CA and server verification"
            )
        catalog = json.loads(cache.read_text())
        self.servers = {
            s["Name"]: s
            for s in catalog["LogicalServers"]
            if s["Status"] == 1
            and s["Tier"] <= catalog["MaxTier"]
            and not s["Features"] & 3
        }

    def profile(self, path):
        return dbus.Interface(
            self.bus.get_object(NM, path), NM + ".Settings.Connection"
        )

    def saved_password(self):
        try:
            secret = self.template.GetSecrets("vpn")["vpn"]["secrets"]["password"]
        except (dbus.DBusException, KeyError):
            return None
        return str(secret) if secret else None

    def remotes(self):
        return [s.strip() for s in self.cfg["vpn"]["data"]["remote"].split(",")]

    def endpoint(self, name):
        if "@" in name and not name.startswith("CH-UK#2@"):
            base, pair = name.split("@", 1)
            ip, _, port = pair.partition(":")
            if (
                base == CONTROL
                or port not in {"51820", "1194", "80", "4569", "5060"}
                or not any(
                    node["EntryIP"] == ip and node["Status"] == 1
                    for node in self.servers.get(base, {}).get("Servers", [])
                )
                or not ipaddress.IPv4Address(ip).is_global
            ):
                raise RuntimeError("Endpoint no longer matches the Proton catalog.")
            return ip
        if name.startswith("CH-UK#2@"):
            pair = name.split("@")[1]
            if pair not in self.remotes():
                raise RuntimeError("Endpoint missing from original profile")
            return pair.split(":")[0]
        if name == CONTROL:
            if self.control_remote not in self.remotes():
                raise RuntimeError("Swiss endpoint missing from original profile")
            return self.control_remote.split(":")[0]
        server = self.servers.get(name)
        if server:
            for node in server["Servers"]:
                ip = ipaddress.ip_address(node["EntryIP"])
                if node["Status"] == 1 and ip.version == 4 and ip.is_global:
                    return str(ip)
        raise RuntimeError(f"No active standard Proton endpoint for {name}")

    def configure(self, name):
        ip = self.endpoint(name)
        cfg = self.template.GetSettings()
        uid = str(uuid.uuid4())
        cfg["connection"] = dbus.Dictionary(
            {
                "id": "VPNRank-" + name + "-" + uid[:8],
                "uuid": uid,
                "type": "vpn",
                "autoconnect": dbus.Boolean(False),
                "permissions": dbus.Array(
                    ["user:" + pwd.getpwuid(os.getuid()).pw_name + ":"], signature="s"
                ),
            },
            signature="sv",
        )
        data = cfg["vpn"]["data"]
        if name == CONTROL:
            data["remote"] = self.control_remote
            # Test authentication alongside the original VPN, without replacing its routes.
            for family in ("ipv4", "ipv6"):
                settings = cfg[family]
                settings["never-default"] = dbus.Boolean(True)
                settings["ignore-auto-routes"] = dbus.Boolean(True)
                settings["ignore-auto-dns"] = dbus.Boolean(True)
                settings["route-table"] = dbus.UInt32(47891)
        else:
            data["remote"] = (
                name.split("@")[1] if "@" in name else f"{ip}:51820, {ip}:1194, {ip}:80"
            )
        data.pop("remote-random", None)
        data["connect-timeout"] = "8"
        data["password-flags"] = "2"
        self.trial_cfg = cfg
        return uid

    def activate(self, uid, password):
        # Anonymous memory file, never written to a filesystem or argv.
        fd = os.memfd_create("vpnrank")
        try:
            os.write(fd, b"vpn.secrets.password:" + password.encode() + b"\n")
            os.lseek(fd, 0, 0)
            proc = subprocess.run(
                [
                    "nmcli",
                    "--wait",
                    "25",
                    "connection",
                    "up",
                    "uuid",
                    uid,
                    "passwd-file",
                    f"/proc/self/fd/{fd}",
                ],
                pass_fds=(fd,),
                capture_output=True,
                timeout=30,
                check=False,
                text=True,
            )
        finally:
            os.close(fd)
        if proc.returncode:
            raise RuntimeError(proc.stderr.strip() or "OpenVPN setup failed")

    @contextmanager
    def trial(self, name, password, *, keep=False):
        uid = self.configure(name)
        profile = self.profile(self.manager.AddConnectionUnsaved(self.trial_cfg))
        success = False
        try:
            self.activate(uid, password)
            yield
            success = True
        finally:
            if not (keep and success):
                profile.Delete()


def password_prompt():
    if not sys.stdin.isatty():
        raise RuntimeError("Run interactively from a terminal.")
    print("Using the OpenVPN username saved in your NetworkManager profile.")
    print("Paste with Ctrl+Shift+V, then press Enter. Input stays invisible.")
    secret = getpass.getpass(
        "Proton OpenVPN password (not account password, entered once): "
    )
    if not secret.strip():
        raise RuntimeError("No password entered.")
    print("Password received. Authentication has not been verified yet.", flush=True)
    return secret
