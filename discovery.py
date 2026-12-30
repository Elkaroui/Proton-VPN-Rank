"""Catalog-wide login checks. Never change the active tunnel."""

import ipaddress
import os
import time
from contextlib import closing

import records
from preflight import LoginRejected, completed_logins, uplink
from udp import login_password


def catalog(backend, countries=None, outside=False):
    # Prefer the lowest-load alias for each active physical address.
    targets = {}
    for name, server in sorted(
        backend.servers.items(), key=lambda item: item[1]["Load"] or 0
    ):
        country = server["ExitCountry"]
        if countries and country not in countries:
            continue
        if outside and "CH" in (server["EntryCountry"], country):
            continue
        for node in server["Servers"]:
            ip = ipaddress.ip_address(node["EntryIP"])
            if node["Status"] == 1 and ip.version == 4 and ip.is_global:
                targets.setdefault(str(ip), name)
    return targets


def history():
    with records.database() as db:
        return db.execute(
            "SELECT rowid,name,ip,port,passed,missed FROM logins ORDER BY passed DESC"
        ).fetchall()


def available(backend, countries=None, outside=False):
    targets = catalog(backend, countries, outside)
    for number, name, ip, port, passed, missed in history():
        if ip not in targets or passed <= missed or passed < time.time() - 86400:
            continue
        pinned = f"{name}@{ip}:{port}"
        try:
            backend.endpoint(pinned)
        except RuntimeError:
            pinned = f"{targets[ip]}@{ip}:{port}"
        if pinned.split("@")[0] != targets[ip] and (countries or outside):
            pinned = f"{targets[ip]}@{ip}:{port}"
        yield number, pinned, passed


def show(backend, countries=None, outside=False):
    rows = list(available(backend, countries, outside))
    if not rows:
        print("No recent successful checks. Run ./vpn scan")
        return
    print("   ID   Server          City                   UDP endpoint             Age")
    for number, pinned, passed in rows:
        name, pair = pinned.split("@")
        city = backend.servers[name]["City"] or backend.servers[name]["ExitCountry"]
        print(
            f"{number:5}   {name:15} {city:22} {pair:24} {max(0, int((time.time() - passed) / 60))} min"
        )
    print("Compare with ./vpn speed ID ID --switch or ./vpn speed --all --switch")


def plan(targets, fresh=False, full=False, remaining=False, imported_ports=None):
    rows = history()
    if imported_ports:
        cutoff = 0 if remaining else time.time() - 3600
        checked = {
            (ip, port)
            for _, _, ip, port, passed, missed in rows
            if max(passed, missed) > cutoff
        }
        jobs = []
        for ip, name in targets.items():
            ports = tuple(imported_ports[ip])
            if not fresh and any((ip, port) in checked for port in ports):
                continue
            jobs.append((name, ip, ports))
        return jobs
    good = {
        ip
        for _, _, ip, port, passed, missed in rows
        if passed > missed and (full or port == 51820)
    }
    done = set()
    if not fresh:
        cutoff = 0 if remaining else time.time() - 3600
        for _, _, ip, port, passed, missed in rows:
            if (not full and port == 51820 and max(passed, missed) > cutoff) or (
                full and passed > max(cutoff, missed)
            ):
                done.add(ip)
    ports = (51820, 1194, 80, 4569, 5060) if full else (51820,)
    return [
        (targets[ip], ip, ports)
        for ip in sorted(targets, key=lambda x: x not in good)
        if ip not in done
    ]


def scan(backend, args, stage):
    targets = catalog(backend, args.country, args.outside)
    if not targets:
        raise RuntimeError("No eligible addresses for these countries.")
    jobs = plan(targets, args.fresh, args.full, args.remaining, backend.imported_ports)
    stage(
        "CATALOG",
        f"{len(targets)} distinct addresses  ·  {len(jobs)} to check  ·  {len(targets) - len(jobs)} skipped",
    )
    if args.dry_run:
        return
    if not jobs:
        stage("PROFILE", "Showing saved results. No new OpenVPN login needed.")
        show(backend, args.country, args.outside)
        return
    dev = uplink()
    secret = login_password(backend, stage)
    stage(
        "DIRECT",
        f"{dev}  ·  {min(args.jobs, len(jobs))} parallel  ·  Ctrl+C keeps results",
    )
    start = time.monotonic()
    hits = 0
    i = 0
    try:
        with closing(completed_logins(backend, secret, dev, jobs, args.jobs)) as stream:
            for i, ((name, ip, ports), result) in enumerate(stream, 1):
                if result:
                    port, elapsed = result
                    number = records.log_login(name, ip, port, True)
                    hits += 1
                    stage(
                        "PASS",
                        f"{i}/{len(jobs)}   ID {number}   {name}   {ip}:{port}   login {elapsed:.1f}s",
                        "32",
                    )
                elif len(ports) == 1 or backend.imported_ports:
                    records.log_login(name, ip, ports[0], False)
                if os.getenv("VPNRANK_DESKTOP") or i % 10 == 0 or i == len(jobs):
                    stage(
                        "PROGRESS",
                        f"{i}/{len(jobs)}   {hits} passed   {time.monotonic() - start:.0f}s",
                    )
    except LoginRejected as exc:
        # Count only the rejected endpoint. Other in-flight checks were cancelled.
        if exc.ip and exc.name and exc.port:
            records.log_login(exc.name, exc.ip, exc.port, False)
            i += 1
        stage(
            "SAVED",
            f"{i}/{len(jobs)} checked  ·  {hits} passed  ·  {len(jobs) - i} unfinished. View with ./vpn found",
            "33",
        )
        raise
    show(backend, args.country, args.outside)
