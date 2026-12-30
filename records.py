"""Local benchmark archive and Blood score adapter."""

import json
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

STATE = Path.home() / ".local/state/vpnrank"
ROOT = Path(__file__).resolve().parent


@contextmanager
def database():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(STATE / "history.sqlite3")
    db.execute(
        "CREATE TABLE IF NOT EXISTS runs (stamp REAL, name TEXT, data TEXT, ip TEXT, PRIMARY KEY(stamp,name))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS logins (ip TEXT, port INTEGER, name TEXT, passed REAL, missed REAL, PRIMARY KEY(ip,port))"
    )
    db.execute(
        "CREATE TABLE IF NOT EXISTS login_times (ip TEXT, port INTEGER, stamp REAL, seconds REAL, PRIMARY KEY(ip,port))"
    )
    db.execute("CREATE TABLE IF NOT EXISTS pairs (pair TEXT PRIMARY KEY, stamp REAL)")
    try:
        with db:
            yield db
    finally:
        db.close()


def remember(rows, stamp=None, ips=None):
    with database() as db:
        when = time.time() if stamp is None else stamp
        db.executemany(
            "INSERT OR IGNORE INTO runs VALUES (?,?,?,?)",
            [(when, k, json.dumps(v), (ips or {}).get(k, "")) for k, v in rows.items()],
        )


def import_previous():
    for filename in ("swiss-baseline.json", "last.json"):
        path = STATE / filename
        if path.exists():
            old = json.loads(path.read_text())
            if old.get("mode") == "udp":
                remember(old["rows"], path.stat().st_mtime)


def known(backend, recent):
    allowed = set(backend.remotes())
    with database() as db:
        db.executemany(
            "INSERT OR REPLACE INTO pairs VALUES (?,?)",
            [
                (pair, time.time() - i)
                for i, pair in enumerate(recent)
                if pair in allowed
            ],
        )
        return [
            p
            for (p,) in db.execute("SELECT pair FROM pairs ORDER BY stamp DESC")
            if p in allowed
        ]


def failures():
    with database() as db:
        last = {
            ip: json.loads(data)
            for ip, data in db.execute(
                "SELECT ip,data FROM runs WHERE stamp>? AND ip!='' ORDER BY stamp",
                (time.time() - 21600,),
            )
        }
    return {ip for ip, data in last.items() if data == "Setup timed out"}


def leaderboard():
    rows = {}
    with database() as db:
        for k, data in db.execute(
            "SELECT name,data FROM runs ORDER BY stamp DESC LIMIT 1500"
        ):
            samples = json.loads(data)
            if isinstance(samples, list) and samples:
                rows.setdefault(k, []).extend(
                    samples[: max(0, 20 - len(rows.get(k, [])))]
                )
    return rows


def scores(rows):
    payload = "".join(
        k + "\t" + " ".join(f"{v}:{t}" for v, t in values) + "\n"
        for k, values in rows.items()
    )
    result = subprocess.run(
        [ROOT / "rank"], input=payload, text=True, capture_output=True, check=True
    )
    return [
        (name, int(score))
        for name, score in (line.split("\t") for line in result.stdout.splitlines())
    ]


def choices(backend, recent):
    rows = leaderboard()
    names = []
    for name, score in scores(rows):
        if not score or not all(v for v, t in rows[name]) or name == "CH-UK#2":
            continue
        try:
            backend.endpoint(name)
        except RuntimeError:
            continue
        names.append(name)
    names.extend("CH-UK#2@" + x for x in known(backend, recent))
    return list(dict.fromkeys(names))


def log_login(name, ip, port, success, elapsed=None):
    when = time.time()
    with database() as db:
        db.execute(
            """INSERT INTO logins VALUES(?,?,?,?,?)
            ON CONFLICT(ip,port) DO UPDATE SET
            name=CASE WHEN excluded.passed>0 THEN excluded.name ELSE logins.name END,
            passed=max(logins.passed,excluded.passed),
            missed=max(logins.missed,excluded.missed)""",
            (ip, port, name, when if success else 0, 0 if success else when),
        )
        if success and elapsed is not None:
            db.execute(
                "INSERT OR REPLACE INTO login_times VALUES(?,?,?,?)",
                (ip, port, when, elapsed),
            )
        return db.execute(
            "SELECT rowid FROM logins WHERE ip=? AND port=?", (ip, port)
        ).fetchone()[0]


def login_history(quick):
    now = time.time()
    with database() as db:
        rows = db.execute(
            "SELECT name,ip,port,passed,missed FROM logins ORDER BY passed DESC"
        ).fetchall()
    previous = [
        (name, ip)
        for name, ip, port, passed, _ in rows
        if passed > now - 86400 and (not quick or port == 51820)
    ]
    misses = {
        ip
        for _, ip, port, _, missed in rows
        if quick and port == 51820 and missed > now - 3600
    }
    return previous, misses


def recent_scores(now):
    """Score the last week by IP and port, even if Proton renames a server."""
    samples = {}
    latest_ok = {}
    with database() as db:
        for name, data in db.execute(
            "SELECT name,data FROM runs WHERE stamp >= ? AND instr(name,'@')>0 ORDER BY stamp DESC LIMIT 1500",
            (now - 7 * 86400,),
        ):
            pair = name.split("@", 1)[1]
            values = json.loads(data)
            valid = isinstance(values, list) and bool(values)
            latest_ok.setdefault(pair, valid and all(v for v, _ in values))
            bucket = samples.setdefault(pair, [])
            if len(bucket) < 20:
                bucket.extend((values if valid else [[0, 0]])[: 20 - len(bucket)])
    ranked = dict(scores(samples)) if samples else {}
    return {pair: (latest_ok[pair], score) for pair, score in ranked.items()}
