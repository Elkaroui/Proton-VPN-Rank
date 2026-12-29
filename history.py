"""Read only NetworkManager OpenVPN outcomes, grouped by process."""

import json
import re
import subprocess


def outcomes(lines):
    pending = {}
    working = {}
    failed = set()
    for line in lines:
        record = json.loads(line)
        pid, msg = record.get("_PID"), record.get("MESSAGE", "")
        if not pid or not isinstance(msg, str):
            continue
        remote = re.search(r"UDPv4 link remote: \[AF_INET\]([\d.]+:\d+)", msg)
        if remote:
            pending[pid] = remote[1]
        elif pid in pending and "Initialization Sequence Completed" in msg:
            endpoint = pending.pop(pid)
            working.pop(endpoint, None)
            working[endpoint] = True
        elif pid in pending and "Server poll timeout" in msg:
            failed.add(pending.pop(pid).split(":")[0])
    return list(reversed(working)), failed - {x.split(":")[0] for x in working}


def recent():
    try:
        log = subprocess.run(
            [
                "journalctl",
                "-b",
                "-t",
                "nm-openvpn",
                "--since",
                "6 hours ago",
                "--no-pager",
                "-o",
                "json",
                "--output-fields=_PID,MESSAGE",
            ],
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
        return outcomes(log.stdout.splitlines())
    except (OSError, subprocess.SubprocessError, ValueError):
        return [], set()
