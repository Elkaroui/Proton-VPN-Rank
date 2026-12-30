"""Check Proton logins on the physical uplink without installing a tunnel."""

import json
import os
import selectors
import shutil
import subprocess as sp
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Event


def uplink():
    routes = json.loads(
        sp.check_output(["ip", "-j", "-4", "route", "show", "default"], text=True)
    )
    for route in sorted(routes, key=lambda r: r.get("metric", 0)):
        dev = route.get("dev", "")
        if (
            dev
            and (Path("/sys/class/net") / dev / "device").exists()
            and route.get("gateway")
        ):
            return dev
    raise RuntimeError("No physical IPv4 default route. Skipping direct checks.")


class LoginRejected(RuntimeError):
    """OpenVPN explicitly rejected authentication."""

    def __init__(self, message, *, name=None, ip=None, port=None):
        super().__init__(message)
        self.name = name
        self.ip = ip
        self.port = port


def rejection_reason(line):
    # Only display recognized categories. Server text may contain private data.
    detail = line.partition("AUTH_FAILED")[2].lower()
    for markers, reason in [
        (
            (
                "too many connections",
                "maximum number of connections",
                "session limit",
                "connection limit",
            ),
            "connection limit",
        ),
        (("rate limit", "too many attempts", "too many requests"), "request limit"),
        (
            ("invalid credentials", "incorrect password", "bad credentials"),
            "credentials rejected",
        ),
        (("account disabled", "account suspended"), "account unavailable"),
    ]:
        if any(m in detail for m in markers):
            return reason
    return "reason unknown"


def completed_logins(backend, password, dev, jobs, workers):
    """Stream results in finish order and reap children on cancellation."""
    stop = Event()

    def check(job):
        name, ip, ports = job
        if stop.is_set():
            return None
        try:
            return login(backend, password, dev, ip, ports, stop=stop)
        except LoginRejected as exc:
            stop.set()
            raise LoginRejected(
                f"{name} ({ip}) {exc}", name=name, ip=ip, port=exc.port
            ) from None
        except BaseException:
            stop.set()
            raise

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="vpn-login")
    try:
        # Keep only one job per worker in flight, so reaching a scan goal
        # cannot leave a catalog of queued login attempts.
        pending = iter(jobs)
        tasks = {}
        while True:
            while len(tasks) < workers and not stop.is_set():
                job = next(pending, None)
                if job is None:
                    break
                tasks[pool.submit(check, job)] = job
            if not tasks:
                break
            done, _ = wait(tasks, return_when=FIRST_COMPLETED)
            for future in done:
                job = tasks.pop(future)
                result = future.result()
                if not stop.is_set():
                    yield job, result
    finally:
        stop.set()
        pool.shutdown(wait=True, cancel_futures=True)


def login(backend, password, dev, ip, ports, *, stop=None):
    route = json.loads(
        sp.check_output(["ip", "-j", "-4", "route", "get", ip, "oif", dev], text=True)
    )
    if not route or route[0].get("dev") != dev:
        raise RuntimeError("Could not verify direct route")
    data = backend.cfg["vpn"]["data"]
    fd = os.memfd_create("vpnrank-login")
    try:
        os.write(fd, (data["username"] + "\n" + password + "\n").encode())
        os.lseek(fd, 0, 0)
        cmd = [
            shutil.which("openvpn") or "/usr/sbin/openvpn",
            "--client",
            "--dev",
            "null",
            "--proto",
            "udp4",
            "--nobind",
            "--bind-dev",
            dev,
            "--route-noexec",
            "--ifconfig-noexec",
            "--route-nopull",
            "--script-security",
            "0",
            "--ca",
            data["ca"],
            "--tls-crypt",
            data["tls-crypt"],
            "--remote-cert-tls",
            "server",
            "--auth-user-pass",
            f"/proc/self/fd/{fd}",
            "--auth-nocache",
            "--server-poll-timeout",
            "12" if len(ports) == 1 else "7",
            "--connect-retry-max",
            "1",
            "--verb",
            "3",
        ]
        for port in ports:
            cmd.extend(["--remote", ip, str(port)])
        with (
            sp.Popen(
                cmd, pass_fds=(fd,), stdout=sp.PIPE, stderr=sp.STDOUT, bufsize=0
            ) as proc,
            selectors.DefaultSelector() as sel,
        ):
            sel.register(proc.stdout, selectors.EVENT_READ)
            start = time.monotonic()
            end = start + (16 if len(ports) == 1 else len(ports) * 8 + 4)
            port = None
            pending = b""
            try:
                while time.monotonic() < end:
                    if stop is not None and stop.is_set():
                        return None
                    if not sel.select(0.2):
                        continue
                    chunk = os.read(proc.stdout.fileno(), 8192)
                    if not chunk:
                        break
                    pending += chunk
                    while b"\n" in pending:
                        raw, pending = pending.split(b"\n", 1)
                        line = raw.decode(errors="replace")
                        if "link remote:" in line:
                            port = int(line.rsplit(":", 1)[-1])
                            start = time.monotonic()
                        if "AUTH_FAILED" in line:
                            raise LoginRejected(
                                f"UDP {port} AUTH_FAILED ({rejection_reason(line)}). Checks stopped.",
                                port=port,
                            )
                        if "VERIFY ERROR" in line:
                            raise RuntimeError("Certificate verification failed.")
                        if (
                            "Options error:" in line
                            or ("Exiting due to fatal error" in line and port is None)
                            or "SO_BINDTODEVICE failed" in line
                        ):
                            raise RuntimeError("OpenVPN setup failed. " + line[:150])
                        if port in ports and (
                            "PUSH_REPLY," in line
                            or "Initialization Sequence Completed" in line
                        ):
                            return port, round(time.monotonic() - start, 2)
                if not port:
                    raise RuntimeError("OpenVPN failed before contacting the server.")
                return None
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(2)
                    except sp.TimeoutExpired:
                        proc.kill()
    finally:
        os.close(fd)
