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

import provision

CONTROL = "CH-UK#2"
SWISS = "62.169.136.133:4569"
NM = "org.freedesktop.NetworkManager"
SETTINGS = "/org/freedesktop/NetworkManager/Settings"


class UDP:
    control_remote = SWISS
    standalone = False
    imported_ports = None

    def __init__(self, template, cache):
        self.bus = dbus.SystemBus()
        self.manager = dbus.Interface(
            self.bus.get_object(NM, SETTINGS), NM + ".Settings"
        )
        self.standalone = provision.SETUP.is_file()
        if self.standalone:
            catalog = json.loads(provision.SETUP.read_text())
            self.identifier = catalog["Profile"]
            location = provision.folder(catalog)
            if not all((location / name).is_file() for name in ("ca.crt", "tls.key")):
                raise provision.SetupRequired(
                    "OpenVPN template files missing. Run setup again."
                )
            if catalog["Source"] == "Imported profile":
                self.imported_ports = catalog["Remotes"]
            self.cfg = {
                "vpn": {
                    "data": {
                        "ca": str(location / "ca.crt"),
                        "tls-crypt": str(location / "tls.key"),
                        "remote-cert-tls": "server",
                        "connection-type": "password",
                        "cipher": "AES-256-GCM",
                        "dev": "tun",
                        "reneg-seconds": "0",
                        "mssfix": "0",
                        "tunnel-mtu": "1500",
                        "password-flags": "2",
                    }
                }
            }
        else:
            for path in self.manager.ListConnections():
                cfg = self.profile(path).GetSettings()
                if cfg["connection"]["id"] == template:
                    self.template = self.profile(path)
                    self.cfg = cfg
                    break
            else:
                raise provision.SetupRequired("Open VPNRank and run OpenVPN setup.")
            vpn = self.cfg["vpn"]
            data = vpn["data"]
            if (
                vpn["service-type"] != NM + ".openvpn"
                or data.get("remote-cert-tls") != "server"
                or not all(data.get(k) for k in ("ca", "tls-crypt", "username"))
                or data.get("proto-tcp") == "yes"
            ):
                raise provision.SetupRequired(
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
        if self.standalone:
            username, password = provision.keyring(self.identifier, "read")
            self.cfg["vpn"]["data"]["username"] = username
            return password
        try:
            secret = self.template.GetSecrets("vpn")["vpn"]["secrets"]["password"]
        except (dbus.DBusException, KeyError):
            return None
        return str(secret) if secret else None

    def remotes(self):
        if self.standalone:
            return []
        return [s.strip() for s in self.cfg["vpn"]["data"]["remote"].split(",")]

    def endpoint(self, name):
        if "@" in name and not name.startswith("CH-UK#2@"):
            base, pair = name.split("@", 1)
            ip, _, port = pair.partition(":")
            if (
                base == CONTROL
                or port not in {"51820", "1194", "80", "4569", "5060"}
                or (
                    self.imported_ports
                    and int(port) not in self.imported_ports.get(ip, [])
                )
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
        if self.standalone:
            data = self.cfg["vpn"]["data"]
            if "username" not in data:
                self.saved_password()
            cfg = dbus.Dictionary(
                {
                    "vpn": dbus.Dictionary(
                        {
                            "service-type": NM + ".openvpn",
                            "data": dbus.Dictionary(data, signature="ss"),
                        },
                        signature="sv",
                    ),
                    "ipv4": dbus.Dictionary({"method": "auto"}, signature="sv"),
                    "ipv6": dbus.Dictionary({"method": "auto"}, signature="sv"),
                },
                signature="sa{sv}",
            )
        else:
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
            ports = (
                self.imported_ports[ip] if self.imported_ports else (51820, 1194, 80)
            )
            data["remote"] = (
                name.split("@")[1]
                if "@" in name
                else ", ".join(f"{ip}:{port}" for port in ports)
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
            detail = proc.stderr.strip()
            if "secret" in detail.lower() or "password" in detail.lower():
                raise RuntimeError(
                    "NetworkManager could not obtain the OpenVPN login. Unlock the desktop keyring and check the saved OpenVPN credentials. "
                    + detail
                )
            raise RuntimeError(detail or "NetworkManager could not start OpenVPN.")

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


def login_password(backend, stage):
    """Report where a login came from without logging either field."""
    password = backend.saved_password()
    if not password:
        return password_prompt()
    source = "the desktop keyring" if backend.standalone else "NetworkManager"
    stage("PROFILE", f"Using saved Proton OpenVPN login from {source}")
    return password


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
