"""Display helpers and local preferences for the VPNRank desktop app."""

import json
import math
from pathlib import Path

DEFAULTS = {
    "mode": 0,
    "goal": 5,
    "workers": 3,
    "full": False,
    "daily_updates": False,
    "outside": False,
    "countries": [],
    "samples": 2,
    "single": 3,
}


def read_settings(path):
    prefs = DEFAULTS.copy()
    try:
        raw = json.loads(path.read_text())
    except (ValueError, OSError):
        return prefs
    if not isinstance(raw, dict):
        return prefs
    for k, lo, hi in [
        ("mode", 0, 3),
        ("goal", 1, 50),
        ("workers", 1, 10),
        ("samples", 2, 20),
        ("single", 2, 20),
    ]:
        if type(raw.get(k)) is int and lo <= raw[k] <= hi:
            prefs[k] = raw[k]
    for k in ("full", "outside", "daily_updates"):
        if isinstance(raw.get(k), bool):
            prefs[k] = raw[k]
    if isinstance(raw.get("countries"), list):
        prefs["countries"] = [
            x
            for x in raw["countries"]
            if isinstance(x, str) and len(x) == 2 and x.isalpha()
        ]
    if prefs["mode"] == 1:
        prefs["full"] = False
    return prefs


def country_names():
    try:
        data = json.loads(Path("/usr/share/iso-codes/json/iso_3166-1.json").read_text())
        names = {r["alpha_2"]: r.get("common_name", r["name"]) for r in data["3166-1"]}
    except (OSError, ValueError, KeyError):
        names = {}
    names.update(
        UK="United Kingdom",
        KR="South Korea",
        TW="Taiwan",
        VN="Vietnam",
        RU="Russia",
        XK="Kosovo",
        US="United States",
    )
    return names


def eta(done, total, seconds):
    if done >= total:
        return "Complete"
    if not done or seconds <= 0:
        return "Estimating time…"
    left = math.ceil((total - done) * seconds / done)
    minutes, seconds = divmod(left, 60)
    return (
        f"About {minutes}m {seconds:02d}s left" if minutes else f"About {seconds}s left"
    )


def auth_hint(line):
    if any(
        msg in line
        for msg in (
            "Run interactively from a terminal",
            "No password entered",
            "Unlock your desktop keyring",
        )
    ):
        return "Unlock your desktop keyring, then open Settings → Connection → Check saved login."
    if "AUTH_FAILED" not in line:
        return ""
    for reason, tip in [
        (
            "connection limit",
            "Close unused Proton VPN sessions, then reduce simultaneous logins in Settings.",
        ),
        (
            "request limit",
            "Pause checking and wait before trying again. Reduce simultaneous logins in Settings.",
        ),
        (
            "credentials rejected",
            "Check the login source in Settings → Connection. Verify your Proton OpenVPN username and password there or in NetworkManager.",
        ),
        (
            "account unavailable",
            "Check your Proton account status before trying again.",
        ),
    ]:
        if reason in line:
            return tip
    return "Proton rejected this login without a recognized reason. Pause checks and review your OpenVPN credentials and active sessions."


def scan_args(prefs):
    args = ["scan", "-j", str(prefs["workers"])]
    if prefs["countries"]:
        args += ["--country", ",".join(prefs["countries"])]
    if prefs["outside"]:
        args.append("--outside")
    if prefs["full"]:
        args.append("--full")
    if prefs["mode"] == 3:
        return args + ["--smart", str(prefs["goal"])]
    return args + [[], ["--remaining"], ["--fresh"]][prefs["mode"]]
