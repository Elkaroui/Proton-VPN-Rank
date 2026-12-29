"""Build portable OpenVPN profiles and serve one download on a trusted LAN."""

import ipaddress
import json
import os
import re
import secrets
import ssl
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer

from udp import CONTROL

PRIVATE = tuple(
    ipaddress.ip_network(cidr)
    for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


def profile(backend, key):
    """Only export allowlisted fields. Never ask NetworkManager for secrets."""
    name, _, pair = key.partition("@")
    if not re.fullmatch(r"[A-Z]{2}(?:-[A-Z0-9]+)*#\d+", name):
        raise ValueError("Invalid server name.")
    if key == CONTROL:
        pairs = backend.remotes()
    else:
        if not pair or backend.endpoint(key) != pair.partition(":")[0]:
            raise ValueError("Select an endpoint from the server list.")
        pairs = [pair]
    remotes = []
    for entry in pairs:
        ip, _, port = entry.partition(":")
        if not ipaddress.IPv4Address(ip).is_global or port not in {
            "80",
            "1194",
            "4569",
            "5060",
            "51820",
        }:
            raise ValueError("Invalid OpenVPN address or port.")
        remotes.append(f"remote {ip} {port}")
    if not remotes:
        raise ValueError("No OpenVPN addresses available.")
    data = backend.cfg["vpn"]["data"]
    if (
        data.get("verify-x509-name")
        or data.get("tls-remote")
        or data.get("peer-fingerprint")
    ):
        raise ValueError(
            "This template has additional identity checks. Export is unavailable."
        )
    ca = Path(data["ca"]).read_text(encoding="ascii").strip()
    tls = Path(data["tls-crypt"]).read_text(encoding="ascii").strip()
    if not re.fullmatch(
        r"-----BEGIN CERTIFICATE-----\n[A-Za-z0-9+/=\n]+\n-----END CERTIFICATE-----", ca
    ):
        raise ValueError("Expected a single CA certificate.")
    ssl.create_default_context(cadata=ca)
    if not re.fullmatch(
        r"-----BEGIN OpenVPN Static key V1-----\n(?:[0-9a-fA-F]{32}\n){16}-----END OpenVPN Static key V1-----",
        tls,
    ):
        raise ValueError("Invalid OpenVPN TLS key file.")
    lines = ["client", "dev tun", "proto udp", *remotes]
    if len(remotes) > 1:
        lines.append("remote-random")
    lines += [
        "resolv-retry infinite",
        "nobind",
        "persist-key",
        "persist-tun",
        "remote-cert-tls server",
        "tls-version-min 1.2",
        "cipher AES-256-GCM",
        "auth-user-pass",
        "reneg-sec 0",
        "tun-mtu 1500",
        "mssfix 0",
        "<ca>",
        ca,
        "</ca>",
        "<tls-crypt>",
        tls,
        "</tls-crypt>",
        "",
    ]
    suffix = "-" + port if pair else ""
    filename = f"VPNRank-{name.replace('#', '-')}{suffix}.ovpn"
    return filename, "\n".join(lines).encode("ascii")


def save(path, payload):
    """Write with owner-only access, even if replacing a permissive file."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(payload)
            tmp.close()
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def networks():
    """Offer physical LAN adapters only. Never listen on VPNs or all addresses."""
    output = subprocess.check_output(
        ["ip", "-j", "-4", "addr", "show", "up"], text=True, timeout=3
    )
    for device in json.loads(output):
        name = device["ifname"]
        if not (Path("/sys/class/net") / name / "device").exists():
            continue
        for addr in device["addr_info"]:
            interface = ipaddress.ip_interface(f"{addr['local']}/{addr['prefixlen']}")
            if any(interface.network.subnet_of(block) for block in PRIVATE):
                yield name, interface


def qr_png(url):
    try:
        return subprocess.run(
            ["qrencode", "-t", "PNG", "-m", "4", "-s", "6", "-l", "M", "-o", "-"],
            input=url.encode("ascii"),
            capture_output=True,
            check=True,
            timeout=5,
        ).stdout
    except FileNotFoundError as exc:
        raise RuntimeError(
            "Install qrencode for phone transfers, or use Save .ovpn."
        ) from exc


class Download(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # The request path contains the one-time token.
        pass

    def do_GET(self):
        self.respond(False)

    def do_POST(self):
        self.respond(True)

    def respond(self, download):
        share = self.server
        if (
            self.headers.get("Host") != share.authority
            or self.path != share.path
            or share.stopped.is_set()
            or time.monotonic() >= share.deadline
        ):
            self.send_error(404)
            return
        if download:
            # A preview request must not consume the file. Serve only one POST.
            share.stopped.set()
            body = share.payload
        else:
            body = f"""<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
<title>VPNRank</title><body style="margin:10% 7%;background:#121415;color:#f1f2eb;font:17px/1.5 system-ui">
<h2 style="color:#c8da79">VPNRank</h2><b>{share.filename}</b>
<p>Download once, then import the file in OpenVPN Connect.</p>
<form method="post"><button style="font:inherit;background:#c8da79;color:#192010;border:0;border-radius:9px;padding:12px 18px">Download .ovpn</button></form>
<p>Enter your Proton OpenVPN credentials only inside OpenVPN Connect. This page never asks for a password.</p>""".encode()
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        if download:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{share.filename}"'
            )
        self.send_header(
            "Content-Type",
            "application/octet-stream" if download else "text/html; charset=utf-8",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if download:
            share.sent.set()


class Transfer(TCPServer):
    """Serial, expiring HTTP download. Construct only after explicit opt-in."""

    def __init__(self, interface, filename, payload):
        if not re.fullmatch(r"[A-Za-z0-9-]+\.ovpn", filename):
            raise ValueError("Invalid download name.")
        self.network = interface.network
        self.filename = filename
        self.payload = payload
        self.path = "/" + secrets.token_urlsafe(24)
        self.stopped = threading.Event()
        self.sent = threading.Event()
        super().__init__((str(interface.ip), 0), Download)
        self.authority = f"{self.server_address[0]}:{self.server_address[1]}"
        self.url = f"http://{self.authority}{self.path}"
        self.timeout = 0.2
        self.deadline = time.monotonic() + 120

    def verify_request(self, request, address):
        request.settimeout(2)
        return ipaddress.ip_address(address[0]) in self.network

    def handle_error(self, request, client_address):
        # A phone may drop a preview connection mid-request.
        pass

    def run(self):
        with self:
            while not self.stopped.is_set() and time.monotonic() < self.deadline:
                self.handle_request()

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()
