"""Catalog-wide login checks. Never change the active tunnel."""

import ipaddress
import os
import time
from collections import Counter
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
        if backend.imported_ports and port not in backend.imported_ports.get(ip, []):
            continue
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


QUICK_LIMIT = 5
UNKNOWN = (2, 0, float("inf"), 0)


def priorities(now=None):
    """Lower sorts first. A login duration is a tie-breaker, never a speed sample."""
    now = time.time() if now is None else now
    recent = records.recent_scores(now)
    ranks = {}
    for pair, (ok, score) in recent.items():
        ranks[pair] = (0 if ok and score else 3, -score, float("inf"), 0)
    with records.database() as db:
        for ip, port, passed, missed, seconds in db.execute(
            """SELECT l.ip,l.port,l.passed,l.missed,t.seconds FROM logins l
               LEFT JOIN login_times t ON l.ip=t.ip AND l.port=t.port AND t.stamp=l.passed
               WHERE max(l.passed,l.missed) >= ?""",
            (now - 7 * 86400,),
        ):
            pair = f"{ip}:{port}"
            group, score, _, _ = ranks.get(pair, (1, 0, 0, 0))
            if missed >= passed:
                group = 3
            ranks[pair] = (
                group,
                score,
                seconds if seconds is not None else float("inf"),
                -passed,
            )
    return ranks


def shortlist(candidates, ranks):
    """Return a few distinct addresses, preserving input order for exact ties."""
    chosen = {}

    def priority(item):
        return ranks.get(item[1].split("@", 1)[1], UNKNOWN)

    for number, key in sorted(candidates, key=priority):
        ip = key.split("@", 1)[1].split(":")[0]
        chosen.setdefault(ip, (number, key))
        if len(chosen) == QUICK_LIMIT:
            break
    return list(chosen.values())


def smart_plan(targets, full=False, imported_ports=None):
    now = time.time()
    ranks = priorities(now)
    cached = {
        (ip, port)
        for _, _, ip, port, passed, missed in history()
        if max(passed, missed) > now - 3600
    }
    counts = Counter()
    ordered = []
    for ip, name in targets.items():
        ports = (
            imported_ports[ip]
            if imported_ports
            else ((51820, 1194, 80, 4569, 5060) if full else (51820,))
        )
        if any((ip, port) in cached for port in ports):
            continue

        def priority(port, ip=ip):
            return ranks.get(f"{ip}:{port}", UNKNOWN)

        ports = tuple(sorted(ports, key=priority))
        rank = priority(ports[0])
        # Spread otherwise equal new candidates across countries, retaining load order.
        region = (rank[0], name[:2])
        ordered.append((rank, counts[region], (name, ip, ports)))
        counts[region] += 1
    ordered.sort(key=lambda item: item[:2])
    return [job for _, _, job in ordered]


def scan(backend, args, stage):
    targets = catalog(backend, args.country, args.outside)
    if not targets:
        raise RuntimeError("No eligible addresses for these countries.")
    goal = getattr(args, "smart", None)
    if goal:
        jobs = smart_plan(targets, args.full, backend.imported_ports)
        stage(
            "PLAN",
            f"Smart scan  ·  Stop after {goal} successful logins  ·  Skip the last hour",
        )
    else:
        jobs = plan(
            targets, args.fresh, args.full, args.remaining, backend.imported_ports
        )
    stage(
        "CATALOG",
        f"{len(targets)} distinct addresses  ·  {len(jobs)} to check  ·  {len(targets) - len(jobs)} skipped",
    )
    if args.dry_run:
        if goal:
            for name, ip, ports in jobs[:10]:
                print(f"  {name}  {ip}  UDP {ports[0]} first")
        return
    if not jobs:
        stage("PROFILE", "Showing saved results. No new OpenVPN login needed.")
        show(backend, args.country, args.outside)
        return
    dev = uplink()
    secret = login_password(backend, stage)
    workers = min(args.jobs, len(jobs), goal or len(jobs))
    stage(
        "DIRECT",
        f"{dev}  ·  {workers} parallel  ·  Ctrl+C keeps results",
    )
    start = time.monotonic()
    hits = 0
    i = 0
    try:
        with closing(completed_logins(backend, secret, dev, jobs, workers)) as stream:
            for i, ((name, ip, ports), result) in enumerate(stream, 1):
                if result:
                    port, elapsed = result
                    number = records.log_login(name, ip, port, True, elapsed)
                    hits += 1
                    stage(
                        "PASS",
                        f"{i}/{len(jobs)}   ID {number}   {name}   {ip}:{port}   login {elapsed:.1f}s",
                        "32",
                    )
                elif len(ports) == 1 or backend.imported_ports or goal:
                    records.log_login(name, ip, ports[0], False)
                if (
                    goal
                    or os.getenv("VPNRANK_DESKTOP")
                    or i % 10 == 0
                    or i == len(jobs)
                ):
                    stage(
                        "PROGRESS",
                        f"{i}/{len(jobs)}   {hits} passed   {time.monotonic() - start:.0f}s",
                    )
                if goal and hits >= goal:
                    break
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
    if goal:
        stage(
            "DONE",
            f"Smart scan  ·  {hits} passed out of {i} checked  ·  {len(jobs) - i} left for later",
        )
    show(backend, args.country, args.outside)
