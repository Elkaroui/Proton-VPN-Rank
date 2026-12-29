"""Session monitor, controlled by the user's systemd instance."""

import curses
import fcntl
import json
import os
import statistics
import subprocess as sp
import sys
import time
from pathlib import Path

import dbus

import records
from records import STATE

UNIT = "vpnrank-monitor.service"
STATUS = STATE / "health.json"
SCRIPT = Path(__file__).resolve().with_name("vpn")


def service(action, recover):
    if action == "stop":
        sp.run(["systemctl", "--user", "stop", UNIT], check=True)
    elif action == "start":
        image = os.environ.get("VPNRANK_APPIMAGE")
        command = [image, "--cli"] if image else [sys.executable, str(SCRIPT)]
        sp.run(
            [
                "systemd-run",
                "--user",
                "--collect",
                "--unit=" + UNIT,
                *command,
                "monitor",
                "run",
            ]
            + (["--recover"] if recover else []),
            check=True,
        )
    elif action == "status":
        print(summary())


def summary():
    if not STATUS.exists():
        return "Monitor off"
    state = json.loads(STATUS.read_text())
    age = int(time.time() - state["time"])
    active = (
        sp.run(
            ["systemctl", "--user", "is-active", "--quiet", UNIT], check=False
        ).returncode
        == 0
    )
    mode = ("recovery" if state["recover"] else "observe") if active else "off"
    return f"Monitor {mode}  ·  {state['message']}  ·  {age}s ago"


def watch(active, tunnel, run, connect, recover):
    missing = bad = 0
    retry = 0
    while True:
        try:
            with (STATE / "lock").open("w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                profiles = active()
                if not profiles:
                    missing += 1
                    bad = 0
                    message = "No VPN"
                    if recover and missing >= 2 and time.monotonic() >= retry:
                        retry = time.monotonic() + 180
                        connect()
                        message = "Recovery attempted"
                        missing = 0
                elif len(profiles) != 1 or not profiles[0].startswith(
                    ("ch-uk-02.protonvpn.udp:", "VPNRank-")
                ):
                    missing = bad = 0
                    message = "Other VPN active, paused"
                else:
                    missing = 0
                    dev = tunnel()
                    try:
                        tcp, dns = map(
                            float,
                            run(
                                "curl",
                                "-q",
                                "-4",
                                "--noproxy",
                                "*",
                                "--interface",
                                "if!" + dev,
                                "-fsS",
                                "--max-time",
                                "8",
                                "-o",
                                "/dev/null",
                                "-w",
                                "%{time_connect} %{time_namelookup}",
                                "https://speed.cloudflare.com/__down?bytes=4096",
                                timeout=10,
                            ).split(),
                        )
                        ms = round(1000 * (tcp - dns))
                        bad = bad + 1 if ms > 600 else 0
                        message = f"{dev}   TCP {ms} ms"
                    except (RuntimeError, sp.TimeoutExpired):
                        bad += 1
                        message = f"{dev}   probe failed"
                    if bad >= 3:
                        message += "   DEGRADED"
        except BlockingIOError:
            message = "Benchmark or recovery in progress"
        except (
            RuntimeError,
            OSError,
            ValueError,
            sp.SubprocessError,
            dbus.DBusException,
        ) as e:
            message = f"Check failed ({type(e).__name__})"
        tmp = STATUS.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"time": time.time(), "message": message, "recover": recover})
        )
        tmp.replace(STATUS)
        print(message, flush=True)
        time.sleep(20)


def dashboard(screen, active, tunnel):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    if curses.has_colors():
        curses.start_color()
        for i, color in enumerate(
            [curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW], 1
        ):
            curses.init_pair(i, color, curses.COLOR_BLACK)
    screen.timeout(2500)
    cursor = 0
    previous = None
    while True:
        screen.erase()
        height, width = screen.getmaxyx()

        def put(y, text, color=0, height=height, width=width):
            if 0 <= y < height and width > 3:
                attr = (
                    curses.color_pair(color) | curses.A_BOLD
                    if color and curses.has_colors()
                    else 0
                )
                screen.addnstr(y, 1, text, width - 2, attr)

        put(
            0,
            "VPNRank   /   Network monitor                         "
            + time.strftime("%H:%M:%S"),
            1,
        )
        try:
            dev = tunnel()
            put(2, "Active   " + (", ".join(active()) or "none") + "    " + dev, 2)
            now = time.monotonic()
            stats = Path("/sys/class/net") / dev / "statistics"
            rx, tx = (
                int((stats / key).read_text()) for key in ("rx_bytes", "tx_bytes")
            )
            if previous and previous[0] == dev:
                factor = 8 / 1e6 / max(0.001, now - previous[1])
                put(
                    1,
                    f"Traffic  ↓ {max(0, rx - previous[2]) * factor:.2f} Mbps     ↑ {max(0, tx - previous[3]) * factor:.2f} Mbps",
                    1,
                )
            else:
                put(1, "Traffic  sampling…")
            previous = (dev, now, rx, tx)
        except (RuntimeError, OSError):
            put(2, "No recognized VPN route", 3)
        put(3, summary())
        rows = records.leaderboard()
        ordered = records.scores(rows)
        cursor = max(0, min(cursor, len(ordered) - 1))
        put(5, "  Endpoint                     Mbps    TCP max   OK       Score", 1)
        start = max(0, cursor - max(0, height - 10))
        for y, (k, score) in enumerate(ordered[start:], 6):
            if y >= height - 2:
                break
            ok = [x for x in rows[k] if x[0]]
            med = statistics.median(x[0] for x in ok) / 1000 if ok else 0
            delay = max((x[1] for x in ok), default=0)
            selected = start + y - 6 == cursor
            bar = "█" * round(12 * score / max(1, ordered[0][1]))
            put(
                y,
                f"{'›' if selected else ' '} {k:26} {med:6.2f} {delay:6} ms  {len(ok)}/{len(rows[k]):<4} {score:6}  {bar}",
                2 if selected else 0,
            )
        put(
            height - 1,
            "↑ ↓ scroll    r refresh    q quit     ·    up to 20 saved samples per endpoint",
            1,
        )
        key = screen.getch()
        if key in (ord("q"), 27):
            return
        cursor += int(key in (curses.KEY_DOWN, ord("j"))) - int(
            key in (curses.KEY_UP, ord("k"))
        )
