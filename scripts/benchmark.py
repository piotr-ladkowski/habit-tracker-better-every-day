"""Latency benchmark against the real app over HTTP, with years of seeded data.

    uv run python scripts/benchmark.py --years 3

Uses a temporary database and development auth; touches nothing else. Prints a Markdown report.
"""

from __future__ import annotations

import argparse
import os
import platform
import re
import resource
import secrets
import socket
import statistics
import tempfile
import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx
import uvicorn
from app.config import Settings
from app.demo import seed_demo
from app.domain.dates import local_today
from app.main import create_app


def pct(values: list[float], p: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--years", type=float, default=3.0)
    ap.add_argument("--n", type=int, default=60, help="requests per scenario")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="bed-bench-"))
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    url = f"http://127.0.0.1:{port}"
    emails = "bench.one@local.test,bench.two@local.test"
    settings = Settings(
        app_env="development",
        database_path=str(tmp / "bench.sqlite3"),
        app_base_url=url,
        app_secret_key=secrets.token_urlsafe(32),
        allowed_emails=emails,
        dev_auth_enabled=True,
    )
    app = create_app(settings)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.05)
    t0 = time.perf_counter()
    summary = seed_demo(app.state.db, settings, weeks=0, years_of_data=args.years)
    seed_s = time.perf_counter() - t0

    import sqlite3

    with sqlite3.connect(
        settings.database_path
    ) as raw:  # fold the WAL in so the size is meaningful
        raw.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    c = httpx.Client(base_url=url, cookies={"bed_dev_email": emails.split(",")[0]}, timeout=30)
    token = re.search(r'X-CSRF-Token": "([^"]+)"', c.get("/more").text).group(1)
    hdr = {"X-CSRF-Token": token, "Origin": url, "HX-Request": "true"}
    today = local_today(settings.app_timezone)

    def timed(fn, n):
        out = []
        for i in range(n):
            a = time.perf_counter()
            r = fn(i)
            out.append((time.perf_counter() - a) * 1000)
            assert r.status_code < 400, (
                r.status_code,
                r.headers.get("x-bed-message"),
                r.request.content,
            )
        return out

    # warm-up (first dashboard computes achievements for the whole history)
    c.get("/dashboard/body", headers={"hx-request": "true"})
    c.get("/")

    rows = []

    def scenario(name, fn, n=args.n, budget=None):
        v = timed(fn, n)
        rows.append((name, n, statistics.median(v), pct(v, 95), max(v), budget))

    # writes: log, change, undo on distinct recent days of the first seeded habit
    days = [today - timedelta(days=i) for i in range(0, 40)]
    hid = 1
    state = {}

    def attempt(key, rev, st):
        return c.post(f"/entries/{hid}", data={"date": key, "state": st, "rev": rev}, headers=hdr)

    # learn each day's current revision (seeded days already have entries) outside the timed run
    for d in days:
        key = d.isoformat()
        r = attempt(key, 0, "full")
        if r.status_code == 409:
            state[key] = int(re.search(r'"rev": (\d+)', r.text).group(1))
        else:
            state[key] = 1

    def write(i):
        key = days[i % len(days)].isoformat()
        r = attempt(key, state[key], "full" if (i // len(days)) % 2 == 0 else "minimum")
        found = re.search(r'"rev": (\d+)', r.text)
        if found:  # the returned row always carries the current revision
            state[key] = int(found.group(1))
        return r

    scenario("write: log or change an entry", write, n=args.n * 2, budget=200)
    scenario("read: Today (/)", lambda i: c.get("/"), budget=300)
    for label, q in [
        ("week", "w=week"),
        ("month", "w=month"),
        ("30 days", "w=30d"),
        ("season", "w=season"),
    ]:
        scenario(
            f"read: dashboard body ({label})",
            lambda i, q=q: c.get(f"/dashboard/body?{q}", headers={"hx-request": "true"}),
            budget=300,
        )
    scenario("read: calendar (month)", lambda i: c.get("/calendar"), budget=300)
    scenario(
        "read: analytics trend",
        lambda i: c.get("/analytics/section/trend", headers={"hx-request": "true"}),
        budget=300,
    )
    scenario(
        "read: analytics habits",
        lambda i: c.get("/analytics/section/habits", headers={"hx-request": "true"}),
        budget=300,
    )
    scenario("read: weekly review", lambda i: c.get("/review"), budget=300)
    scenario("read: habits list", lambda i: c.get("/habits"), budget=300)
    scenario("export: full JSON", lambda i: c.get("/export/data.json"), n=10)

    # idle CPU over 5 seconds
    cpu0 = time.process_time()
    w0 = time.perf_counter()
    time.sleep(5)
    idle_cpu = (time.process_time() - cpu0) / (time.perf_counter() - w0) * 100

    db = Path(settings.database_path)
    rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    static = Path("app/static")
    assets = {
        p.name: p.stat().st_size
        for p in [
            static / "app.css",
            static / "app.js",
            static / "vendor" / "htmx-2.0.11.min.js",
            static / "vendor" / "chart-4.6.3.umd.min.js",
        ]
    }
    home = c.get("/")

    print(f"## Benchmark ({time.strftime('%Y-%m-%d')})\n")
    print(
        f"- Hardware: {cpu_model()}, {os.cpu_count()} logical CPUs, {platform.system()} {platform.release()}"
    )
    print(
        f"- Dataset: {summary}; database {db.stat().st_size / 1e6:.1f} MB; seeding took {seed_s:.1f}s"
    )
    print(
        "- Method: real Uvicorn on loopback, one worker, sequential requests from one client, warm cache\n"
    )
    print("| Scenario | n | p50 ms | p95 ms | max ms | p95 budget |")
    print("|---|---:|---:|---:|---:|---|")
    for name, n, p50, p95, mx, budget in rows:
        flag = (
            "" if budget is None else (f"{budget} ms " + ("ok" if p95 < budget else "**EXCEEDED**"))
        )
        print(f"| {name} | {n} | {p50:.1f} | {p95:.1f} | {mx:.1f} | {flag} |")
    print(f"\n- Idle CPU (5 s sample, process incl. benchmark client): {idle_cpu:.1f}%")
    print(f"- Peak RSS of the benchmark process (server + client + seeding): {rss_mb:.0f} MB")
    print("- Static assets (bytes): " + ", ".join(f"{k} {v}" for k, v in assets.items()))
    print(f"- Today page HTML: {len(home.content)} bytes")
    server.should_exit = True


if __name__ == "__main__":
    main()
