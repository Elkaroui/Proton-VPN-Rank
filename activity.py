"""Translate VPNRank output into concise, searchable desktop events."""

import re
from dataclasses import dataclass

TITLES = {
    "use": "Connect",
    "personal": "Connect personal VPN",
    "scan": "Find servers",
    "current": "Test current VPN",
    "speed": "Test selected servers",
    "disconnect": "Disconnect",
}


@dataclass(frozen=True)
class Event:
    kind: str
    title: str
    message: str


# Keep diagnostics intact, but omit terminal-only tables, shortcut commands and
# repetitive counters. The UI shows live counters separately.
def event(line):
    if line.startswith(
        (
            "VPNRank  ·",
            "PROGRESS ",
            "Use winner:",
            "Compare with ./vpn",
            "ID   Server",
            "No recent successful checks.",
        )
    ):
        return None
    if line.startswith("Server ") and "Median Mbps" in line:
        return None
    if re.match(r"^\d+\s+\S+#\d+\s+", line):
        return None
    result = re.fullmatch(r"(\S+)\s+(\d+/\d+)\s+([\d.]+)\s+(\d+) ms\s+(\d+)", line)
    if result:
        name, ok, speed, tcp, score = result.groups()
        return Event(
            "success" if ok.split("/")[0] == ok.split("/")[1] else "warning",
            "Result",
            f"{name.split('@')[0]}  ·  {speed} Mbps  ·  {tcp} ms  ·  {ok} passed  ·  Score {score}",
        )
    sample = re.match(r"^(\d+) / (\d+)\s+(.+)", line)
    if sample:
        return Event("success", "Sample", f"{sample[1]}/{sample[2]}  ·  {sample[3]}")
    stage, _, detail = line.partition(" ")
    detail = re.sub(r"\s*·\s*|\s{2,}", "  ·  ", detail.strip())
    if stage in {"DIRECT", "CHECK"}:
        detail = detail.replace(
            "Ctrl+C keeps results", "Stop keeps completed checks"
        ).replace("Ctrl+C cancels", "Stop to cancel")
    if stage == "PENDING":
        detail = detail.split("Continue with")[0] + "Use Resume tests to continue."
    if stage == "SAVED":
        detail = detail.split("View with")[0].strip()
    if stage in {"PASS", "ONLINE", "FINISHED", "DONE", "BEST"}:
        return Event(
            "success",
            {"PASS": "Login", "ONLINE": "Connected"}.get(stage, stage.title()),
            detail,
        )
    if stage in {"FAILED", "MISSED", "STOP", "SKIP", "FALLBACK", "PENDING"}:
        return Event("warning", stage.title(), detail)
    if stage in {
        "CONNECT",
        "SWITCH",
        "RECHECK",
        "MEASURE",
        "RESTORE",
        "PLAN",
        "CATALOG",
        "DIRECT",
        "CHECK",
        "OFFLINE",
        "SAVED",
        "RECOVER",
        "PROFILE",
    }:
        return Event("info", stage.title(), detail)
    if line.startswith("NO LOGIN"):
        return Event("warning", "No login", line[8:].strip())
    return Event("warning", "Issue", line)
