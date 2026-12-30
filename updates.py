"""Check stable VPNRank releases and replace a running, user-owned AppImage."""

import hashlib
import json
import os
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

REPO = "Elkaroui/Proton-VPN-Rank"
RELEASES = f"https://github.com/{REPO}/releases"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET = "VPNRank-x86_64.AppImage"
MAX_SIZE = 64 * 1024 * 1024
MANIFEST = Path(__file__).with_name("package.blood").read_text()
VERSION = re.search(r'version:\s*"([^"]+)"', MANIFEST)[1]


def version(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{1,8}(?:\.[0-9]{1,8}){2}", value
    ):
        raise ValueError("Expected a stable version number.")
    return tuple(map(int, value.split(".")))


def fetch(url, limit, output=subprocess.PIPE):
    try:
        return subprocess.run(
            [
                "curl",
                "-q",
                "-fsSL",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--connect-timeout",
                "8",
                "--max-time",
                "60" if url != API else "15",
                "--max-filesize",
                str(limit),
                url,
            ],
            stdout=output,
            stderr=subprocess.PIPE,
            check=True,
            timeout=65,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(
            "GitHub request failed. Check your connection and try again."
        ) from None


@dataclass(frozen=True)
class Release:
    number: str
    size: int
    digest: str


def latest():
    try:
        data = json.loads(fetch(API, 1024 * 1024))
        tag = data["tag_name"]
        if data["draft"] or data["prerelease"] or not tag.startswith("v"):
            raise ValueError
        version(tag[1:])
        (asset,) = [a for a in data["assets"] if a["name"] == ASSET]
        size, digest = asset["size"], asset["digest"]
        if (
            type(size) is not int
            or not 0 < size <= MAX_SIZE
            or not re.fullmatch("sha256:[0-9a-f]{64}", digest)
        ):
            raise ValueError
        return Release(tag[1:], size, digest[7:])
    except (AttributeError, KeyError, TypeError, ValueError):
        raise RuntimeError(
            "No stable AppImage with a GitHub SHA-256 digest was found."
        ) from None


def check_header(stream):
    header = stream.read(20)
    if not (
        header[:6] == b"\x7fELF\x02\x01"
        and header[8:11] == b"AI\x02"
        and header[18:20] == b"\x3e\x00"
    ):
        raise RuntimeError("Expected a Linux x86-64 AppImage.")


def identity(path):
    info = path.lstat()
    if not (
        path.is_absolute()
        and path.suffix.lower() == ".appimage"
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and os.access(path, os.W_OK | os.X_OK)
        and os.access(path.parent, os.W_OK)
    ):
        raise RuntimeError("Use a writable AppImage owned by your user.")
    with path.open("rb") as stream:
        check_header(stream)
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


@dataclass(frozen=True)
class Target:
    path: Path
    original: tuple

    @classmethod
    def running(cls):
        image = os.getenv("VPNRANK_APPIMAGE")
        if image and image == os.getenv("APPIMAGE"):
            try:
                path = Path(image)
                return cls(path, identity(path))
            except (RuntimeError, OSError):
                pass
        return None

    def install(self, number):
        if version(number) <= version(VERSION):
            raise RuntimeError("This version is already installed or older.")
        # Never trust cached metadata or a download URL supplied in a response.
        release = latest()
        if release.number != number:
            raise RuntimeError("The release changed. Check for updates again.")
        url = f"{RELEASES}/download/v{number}/{ASSET}"
        with tempfile.NamedTemporaryFile(
            dir=self.path.parent, prefix=".vpnrank-", delete=False
        ) as tmp:
            try:
                fetch(url, release.size, tmp)
                tmp.seek(0)
                if os.fstat(tmp.fileno()).st_size != release.size:
                    raise RuntimeError("Incomplete AppImage download. Please retry.")
                check_header(tmp)
                tmp.seek(0)
                digest = hashlib.sha256()
                for block in iter(lambda: tmp.read(1024 * 1024), b""):
                    digest.update(block)
                if digest.hexdigest() != release.digest:
                    raise RuntimeError(
                        "The AppImage failed the SHA-256 check. Download discarded."
                    )
                if identity(self.path) != self.original:
                    raise RuntimeError(
                        "The AppImage changed on disk. Quit and reopen VPNRank."
                    )
                os.fchmod(tmp.fileno(), self.path.stat().st_mode & 0o777)
                os.fsync(tmp.fileno())
                tmp.close()
                os.replace(tmp.name, self.path)
            finally:
                Path(tmp.name).unlink(missing_ok=True)
