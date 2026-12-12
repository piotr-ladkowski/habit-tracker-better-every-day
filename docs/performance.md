# Performance

Targets from the brief: p95 below **200 ms for writes** and below **300 ms for the dashboard**,
with years of data. Measured with `scripts/benchmark.py` (real Uvicorn, one worker, loopback,
sequential requests). Reproduce with:

```bash
uv run python scripts/benchmark.py --years 3
```

The numbers below are **from a development workstation, not from your homelab**. The relative
picture holds (a write is a few milliseconds, the dashboard recomputes from history), but measure
on the real node, with the 500m CPU limit, before trusting any absolute figure.

- Hardware: AMD Ryzen 7 8745H w/ Radeon 780M Graphics, 16 logical CPUs, Linux 7.0.0-44-generic
- Dataset: seeded 2 users and 8969 entries (156 weeks) for: bench.one@local.test, bench.two@local.test; database 1.4 MB; seeding took 0.4s
- Method: real Uvicorn on loopback, one worker, sequential requests from one client, warm cache

| Scenario | n | p50 ms | p95 ms | max ms | p95 budget |
|---|---:|---:|---:|---:|---|
| write: log or change an entry | 120 | 4.9 | 7.6 | 66.2 | 200 ms ok |
| read: Today (/) | 60 | 4.3 | 5.0 | 8.2 | 300 ms ok |
| read: dashboard body (week) | 60 | 52.7 | 111.9 | 172.2 | 300 ms ok |
| read: dashboard body (month) | 60 | 52.5 | 111.3 | 113.4 | 300 ms ok |
| read: dashboard body (30 days) | 60 | 53.0 | 113.4 | 122.0 | 300 ms ok |
| read: dashboard body (season) | 60 | 53.6 | 113.2 | 123.3 | 300 ms ok |
| read: calendar (month) | 60 | 10.6 | 14.9 | 72.9 | 300 ms ok |
| read: analytics trend | 60 | 21.1 | 24.7 | 28.6 | 300 ms ok |
| read: analytics habits | 60 | 22.5 | 27.1 | 91.7 | 300 ms ok |
| read: weekly review | 60 | 22.8 | 82.9 | 88.9 | 300 ms ok |
| read: habits list | 60 | 2.4 | 4.0 | 7.4 | 300 ms ok |
| export: full JSON | 10 | 65.2 | 135.0 | 135.0 |  |

- Idle CPU (5 s sample, process incl. benchmark client): 0.1%
- Peak RSS of the benchmark process (server + client + seeding): 151 MB
- Static assets (bytes): app.css 13835, app.js 4667, htmx-2.0.11.min.js 52182, chart-4.6.3.umd.min.js 222343
- Today page HTML: 23017 bytes

## Reading the results

* Writes (log, change) take about 5 ms at the median. A write is one `BEGIN IMMEDIATE` transaction plus
  an audit row. The worst single write seen was 66 ms (cause not investigated; well inside the 200 ms budget).
* Dashboard figures are recomputed from the full history on every request (no cache), scoring two
  people over every period of the chosen window. That is what makes a correction show up
  immediately and keeps the numbers explainable. Cost should grow roughly with the amount of history (not measured
  beyond 3 years), so re-measure after several more years of use. If it ever needs to be faster, the first
  step is memoising per-week scores keyed by the data revision; it is deliberately not built now.
* The first dashboard request after a restart also reconciles achievements for the whole history.
* The Today page transfers about 23 KB of HTML. Scripts and styles are served locally, fingerprinted
  and cached immutably, so a repeat visit transfers only the HTML and the HTMX fragments.
* Chart.js (222 KB) loads only on pages that draw charts (Dashboard, Analytics).
* Idle CPU is about 0.1%. The pod requests 50m CPU and 128 MiB, and the process stays well inside those.

## Not measured

Concurrent users (there are two people), network latency, Longhorn/disk latency under the real
volume, a cold start of a new image (migration time on a large database), memory on a real node.
