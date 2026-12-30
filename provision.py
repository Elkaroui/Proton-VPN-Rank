"""Standalone setup: import only Proton trust material and keep logins in libsecret."""

import hashlib
import ipaddress
import json
import os
import re
import shutil
import site
import ssl
import subprocess
import sysconfig
import tempfile
import uuid
from pathlib import Path

from records import STATE

SETUP = STATE / "setup.json"
PROTON_CACHE = Path.home() / ".cache/Proton/VPN/serverlist.json"
# Fingerprint of the decoded shared TLS block, never the key itself.
PROTON_TLS = "41e6d364dc6063c4388469f556af139cd901739b8f37e0a32f886df529cb216f"
CERTIFICATE = r"-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\n]+-----END CERTIFICATE-----"
STATIC_KEY = r"-----BEGIN OpenVPN Static key V1-----\n(?:[a-fA-F0-9]{32}\n){16}-----END OpenVPN Static key V1-----"
URL = "https://raw.githubusercontent.com/qdm12/gluetun-servers/HEAD/pkg/servers/protonvpn.json"
# SHA-256 of the DER-encoded ProtonVPN Root CA in Proton's Linux UDP profiles.
PROTON_ROOT = "474792c86ca0e72f6c04ea87cbfd499da38c58f4466e7b258cdf67da34656e31"
PORTS = (51820, 1194, 80, 4569, 5060)


class SetupRequired(RuntimeError):
    pass


def verify_root(cert):
    der = ssl.PEM_cert_to_DER_cert(cert)
    if hashlib.sha256(der).hexdigest() != PROTON_ROOT:
        raise ValueError(
            "Unrecognized Proton VPN root certificate. Check the source of the file."
        )


def package_locations():
    roots = [
        *site.getsitepackages(),
        sysconfig.get_path("purelib"),
        "/usr/lib/python3/dist-packages",
        site.getusersitepackages(),
    ]
    for root in dict.fromkeys(roots):
        if root and Path(root).is_absolute():
            yield Path(root) / "proton/vpn"


def package_block(path, pattern):
    # Read known data blocks as plain text. Never import a third-party module.
    if not path.is_file() or path.stat().st_size > 262144:
        return None
    blocks = re.findall(pattern, path.read_text(encoding="utf-8"))
    return blocks[0] if len(blocks) == 1 else None


def detect_profile():
    """Return validated, local OpenVPN material or leave file import available."""
    for base in package_locations():
        try:
            ca = package_block(base / "connection/constants.py", CERTIFICATE)
            if not ca:
                continue
            verify_root(ca)
            key = package_block(
                base / "backend/networkmanager/protocol/openvpn/openvpn.py", STATIC_KEY
            )
            if key:
                binary = bytes.fromhex("".join(key.splitlines()[1:-1]))
                if hashlib.sha256(binary).hexdigest() == PROTON_TLS:
                    return ca, key, {}
        except (OSError, ValueError):
            continue
    return None


def read_profile(path):
    with Path(path).open("rb") as source:
        raw = source.read(262145)
    if len(raw) > 262144:
        raise ValueError("Choose one Proton Linux UDP .ovpn file.")
    text = raw.decode("utf-8-sig").replace("\r\n", "\n")
    # Do not import or execute OpenVPN directives, hooks, or external file paths.
    options = [
        line.split("#", 1)[0].split(";", 1)[0].split() for line in text.splitlines()
    ]
    if (
        [row[1:] for row in options if row[:1] == ["proto"]]
        not in ([["udp"]], [["udp4"]])
        or ["remote-cert-tls", "server"] not in options
        or ["auth-user-pass"] not in options
        or any(
            row[:1] in (["verify-x509-name"], ["tls-remote"], ["peer-fingerprint"])
            for row in options
        )
    ):
        raise ValueError(
            "Choose a standard Proton Linux OpenVPN UDP file with server verification."
        )
    cert = re.findall(rf"<ca>\s*({CERTIFICATE})\s*</ca>", text)
    tls = re.findall(
        rf"<tls-crypt>\s*(?:#[^\n]*\n\s*)*({STATIC_KEY})\s*</tls-crypt>", text
    )
    if len(cert) != 1 or len(tls) != 1:
        raise ValueError(
            "Missing inline Proton CA or tls-crypt key. Download a current Linux UDP file."
        )
    verify_root(cert[0])
    remotes = {}
    for row in options:
        if (
            row[:1] != ["remote"]
            or len(row) < 3
            or row[3:] not in ([], ["udp"], ["udp4"])
        ):
            continue
        try:
            ip = ipaddress.IPv4Address(row[1])
            port = int(row[2])
        except ValueError:
            continue
        if ip.is_global and not ip.is_multicast and port in PORTS:
            ports = remotes.setdefault(str(ip), [])
            if port not in ports:
                ports.append(port)
    if not remotes:
        raise ValueError("No supported UDP server addresses in this profile.")
    return cert[0], tls[0], remotes


def keyring(identifier, action, credentials=None):
    try:
        import gi

        gi.require_version("Secret", "1")
        from gi.repository import GLib, Secret
    except (ImportError, ValueError):
        raise RuntimeError(
            "Install the libsecret Python GI binding to use desktop keyring storage."
        ) from None
    schema = Secret.Schema.new(
        "local.vpnrank.OpenVPN",
        Secret.SchemaFlags.NONE,
        {"profile": Secret.SchemaAttributeType.STRING},
    )
    attrs = {"profile": identifier}
    try:
        if action == "status":
            # Query metadata only. Opening Settings must not unlock or load secrets.
            items = Secret.password_search_sync(
                schema, attrs, Secret.SearchFlags.ALL, None
            )
            if not items:
                return "missing"
            return "locked" if all(item.get_locked() for item in items) else "saved"
        if action == "store":
            if Secret.password_store_sync(
                schema,
                attrs,
                Secret.COLLECTION_DEFAULT,
                "VPNRank OpenVPN",
                json.dumps(credentials),
                None,
            ):
                return
        elif action == "remove":
            Secret.password_clear_sync(schema, attrs, None)
            return
        elif action == "read":
            value = Secret.password_lookup_sync(schema, attrs, None)
            if value:
                user, password = json.loads(value)
                validate(user, password)
                return user, password
    except (GLib.Error, ValueError, TypeError):
        pass
    raise RuntimeError(
        "Unlock your desktop keyring or run OpenVPN setup again. A Secret Service keyring is required."
    )


def validate(user, password):
    if not all(
        isinstance(v, str) and v.strip() and not any(c in v for c in "\r\n\0")
        for v in (user, password)
    ):
        raise ValueError("Enter your Proton OpenVPN username and password.")


def server(name, city, ips, tier):
    country = name[:2]
    return {
        "Name": name,
        "City": city,
        "ExitCountry": country,
        "EntryCountry": country,
        "Tier": tier,
        "Load": None,
        "Features": 0,
        "Status": 1,
        "Servers": [{"EntryIP": ip, "Status": 1} for ip in ips],
    }


def catalog(raw, tier):
    rows = []
    for item in raw["servers"]:
        if (
            item.get("vpn") != "openvpn"
            or item.get("udp") is not True
            or item.get("secure_core")
            or item.get("tor")
            or (not tier and item.get("free") is not True)
        ):
            continue
        name = item["server_name"]
        city = item.get("city") or name[:2]
        if (
            not re.fullmatch(r"[A-Z]{2}(?:-[A-Z0-9]+)?#\d+", name)
            or not city.isprintable()
            or len(city) > 100
        ):
            continue
        ips = []
        for value in item["ips"]:
            ip = ipaddress.ip_address(value)
            if ip.version == 4 and ip.is_global and not ip.is_multicast:
                ips.append(str(ip))
        if ips:
            rows.append(server(name, city, ips, 0 if item.get("free") else 2))
    if not rows:
        raise ValueError("No compatible servers found.")
    return rows


def download(tier):
    try:
        response = subprocess.run(
            [
                "curl",
                "-q",
                "-fsS",
                "--max-time",
                "18",
                "--max-filesize",
                "6000000",
                URL,
            ],
            capture_output=True,
            timeout=20,
            check=True,
        )
        return catalog(json.loads(response.stdout), tier)
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        raise RuntimeError("Gluetun server list unavailable.") from None


def proton_catalog(tier):
    """Read only the public server fields needed by the scanner."""
    try:
        if not PROTON_CACHE.is_file() or PROTON_CACHE.stat().st_size > 64 * 1024 * 1024:
            return [], tier
        raw = json.loads(PROTON_CACHE.read_bytes())
        limit = tier if tier is not None else (2 if raw.get("MaxTier") in (2, 3) else 0)
        rows = []
        for item in raw["LogicalServers"]:
            if (
                item["Status"] != 1
                or item["Tier"] > limit
                or item["Features"] & 3
                or not re.fullmatch(r"[A-Z]{2}(?:-[A-Z0-9]+)?#\d+", item["Name"])
            ):
                continue
            ips = []
            for node in item["Servers"]:
                if node["Status"] != 1:
                    continue
                ip = ipaddress.ip_address(node["EntryIP"])
                if ip.version == 4 and ip.is_global and not ip.is_multicast:
                    ips.append(str(ip))
            city = item.get("City") or item["ExitCountry"]
            if not ips or not city.isprintable() or len(city) > 100:
                continue
            row = server(item["Name"], city, ips, item["Tier"])
            row["EntryCountry"] = item["EntryCountry"]
            row["ExitCountry"] = item["ExitCountry"]
            if isinstance(item.get("Load"), int):
                row["Load"] = item["Load"]
            rows.append(row)
        return rows, limit if rows else tier
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return [], tier


def detected_catalog(tier, online):
    rows, tier = proton_catalog(tier)
    tier = tier or 0
    if rows:
        return "Proton cache", rows, tier
    if online:
        try:
            return "Gluetun", download(tier), tier
        except RuntimeError:
            pass
    raise RuntimeError(
        "No server list available. Allow the Gluetun download, refresh Proton’s server list or import a UDP .ovpn file."
    )


def commit(data):
    with tempfile.NamedTemporaryFile(mode="w", dir=SETUP.parent, delete=False) as tmp:
        try:
            json.dump(data, tmp)
            tmp.close()
            os.replace(tmp.name, SETUP)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def folder(data):
    return SETUP.parent / ("profile-" + uuid.UUID(data["Profile"]).hex)


def install(profile, user, password, tier, online):
    validate(user, password)
    ca, tls, remotes = profile
    automatic = not remotes and tier is None
    if not remotes:
        source, rows, tier = detected_catalog(tier, online)
    else:
        tier = tier or 0
        source = "Imported profile"
        rows = [server("XX#1", "Imported profile", remotes, 0)]
        if online:
            try:
                rows = download(tier)
                source = "Gluetun"
            except RuntimeError:
                pass
    data = {
        "Profile": uuid.uuid4().hex,
        "MaxTier": tier,
        "AutoPlan": automatic,
        "Online": online,
        "Template": "File" if remotes else "Proton libraries",
        "Source": source,
        "LogicalServers": rows,
        "Remotes": remotes,
    }
    SETUP.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    previous = None
    if SETUP.exists():
        try:
            previous = uuid.UUID(json.loads(SETUP.read_text())["Profile"]).hex
        except (ValueError, TypeError, KeyError, AttributeError):
            pass
    location = folder(data)
    location.mkdir(mode=0o700)
    stored = False
    try:
        for name, body in (("ca.crt", ca), ("tls.key", tls)):
            with (location / name).open("x") as target:
                os.fchmod(target.fileno(), 0o600)
                target.write(body + "\n")
        keyring(data["Profile"], "store", (user, password))
        stored = True
        commit(data)
    except Exception:
        shutil.rmtree(location, ignore_errors=True)
        if stored:
            keyring(data["Profile"], "remove")
        raise
    if previous:
        try:
            keyring(previous, "remove")
        except RuntimeError:
            pass
        shutil.rmtree(folder({"Profile": previous}), ignore_errors=True)
    return data


def refresh():
    data = json.loads(SETUP.read_text())
    if data.get("Template") == "Proton libraries":
        tier = None if data.get("AutoPlan") else data["MaxTier"]
        data["Source"], data["LogicalServers"], data["MaxTier"] = detected_catalog(
            tier, data["Online"]
        )
    elif data["Online"]:
        data["LogicalServers"] = download(data["MaxTier"])
        data["Source"] = "Gluetun"
    else:
        return data
    if data["Profile"] != json.loads(SETUP.read_text())["Profile"]:
        raise RuntimeError("Setup changed during refresh. Try again.")
    commit(data)
    return data
