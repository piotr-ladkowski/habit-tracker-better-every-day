# Operations: observability, backups and upgrades

Step-by-step commands for the homelab are in `docs/runbook.pl.md` (Polish). This document explains
how things work and why.

## Logs

One JSON object per line on stdout. Only allowlisted fields are ever emitted:
`ts`, `level`, `logger`, `event`, `method`, `route` (the route *template*, never the URL),
`status`, `duration_ms`, `outcome`, `category`, `request_id`, `trace_id`, `span_id`, schema revisions
and byte counts. Exception text, request bodies, query strings, cookies, headers, emails,
names and ids are never logged. Uvicorn's access log is disabled because it would print raw URLs.
Events: `startup`, `shutdown`, `migration_start`, `migration_done`, `pre_upgrade_backup_ok`,
`startup_failed`, `auth_failure` (with a category such as `expired`, `bad_signature`,
`not_allowed`), `csrf_rejected`, `validation_error`, `db_error`, `unhandled_error`, `request`.
The node agent already ships pod logs; the app opens no second log stream.

Find a request: copy `trace_id` from a log line into Tempo or SigNoz, or search the trace id in the logs.

## Metrics (`/metrics`, Prometheus text format)

| Series | Labels |
|---|---|
| `bed_http_requests_total` | `method`, `route` (template), `status_class` (`2xx`...) |
| `bed_http_request_duration_seconds` (histogram) | `method`, `route` |
| `bed_save_failures_total` | `reason` (`locked`, `db_error`) |

Label values are bounded: methods are whitelisted, routes are templates, unmatched routes are
`unmatched`. No user, habit or id ever becomes a label. The Service carries the
`prometheus.io/*` annotations; no remote write and no duplicate OTLP metrics.

`/metrics`, `/healthz` and `/readyz` are for the cluster only. nginx returns 404 for them publicly,
and the app returns 404 too when a request carries Cloudflare edge headers.

## Traces

Initialised once, programmatically (never together with `opentelemetry-instrument`). The W3C
`traceparent` that `homelab-nginx` injects is continued, so one trace spans nginx and the app.
Only `traceparent`/`tracestate` are propagated; baggage is ignored, and trace context is never
treated as identity. Every span passes through an allowlist exporter that drops URLs, queries,
client addresses, user agents, events (which carry exception messages) and status descriptions.
The OTLP exporter batches with a bounded queue (512 spans), and shutdown waits at most 3 seconds.

## Probes

| Probe | Path | Meaning |
|---|---|---|
| liveness | `/healthz` | the process is up. Independent of the database, Cloudflare and the collector |
| startup, readiness | `/readyz` | initialised, database reachable, schema at the expected revision |

Neither depends on the Cloudflare key endpoint or on telemetry, so an outage there cannot make
Kubernetes restart the app.

## Data model and durability

SQLite in WAL mode with `synchronous=FULL` and foreign keys on. There are two connection pools on
the same file: readers (plain `BEGIN`) and one writer (`BEGIN IMMEDIATE`, so a write never starts
as a read and then fails to upgrade). If another process holds the write lock longer than
`SQLITE_BUSY_TIMEOUT_MS`, the person sees "database temporarily busy, nothing was saved, retry"
(HTTP 503 with `Retry-After`), never a half-written change. Exactly one replica and one worker
may run, and the Deployment uses `Recreate`.

## Backups

The database is **never copied as a live file**. `python -m app.cli backup` uses SQLite's Online
Backup API from a read-only connection, writes to a temporary file in the destination directory,
verifies it (`PRAGMA integrity_check` and `foreign_key_check`), switches it to a single-file journal
mode, fsyncs, and only then renames it into place. A failure leaves nothing behind and exits
non-zero. Snapshots are named `better-every-day-<UTC timestamp>.sqlite3`. There is no backup
download endpoint in the web app.

Recipes (including a `kubectl exec` streaming one) are in the runbook. The streaming form stages the
verified snapshot in `/tmp` (a 64 MiB `emptyDir` in the manifests) before sending it, so raise
that limit if the database ever approaches that size.

### Off-PVC copies

Longhorn replicas and the Argo CD retention annotation are **not** backups. They protect against a
dead disk, not against a bad write, deletion of the PVC or a corrupted database. Keep verified
snapshots somewhere else:

* a scheduled job on a machine that has `kubectl` access runs the streaming recipe, verifies the
  file with `python -m app.cli verify`, and only then moves it into place
* encrypt before it leaves your control (for example `age` or `gpg`, or Restic/Kopia, which encrypt
  by default)
* retention: for example daily for 14 days, weekly for 8 weeks, monthly for 12 months
* **do a restore drill** every few months. A backup you have not restored is a hope

The app does not run a CronJob: a second pod cannot mount a `ReadWriteOnce` volume that is already
attached on another node, and an in-cluster job would add a service this homelab does not otherwise have.

## Upgrades

On startup the app compares the database revision with the code:

* equal: start
* older and known: write and verify a `pre-upgrade-*.sqlite3` snapshot in `/data/backups/`, abort
  if that fails, then migrate
* unknown or newer than the code: **refuse to start**. An old image never runs on a newer schema

The snapshot in `/data/backups` lives on the same volume, so it protects against a failed migration,
not against losing the volume. Take an off-PVC backup first (the runbook says how). Rolling back the
image alone is safe only when the schema did not change. Otherwise restore the matching snapshot,
accepting that writes made after it are lost.

## Restore

Restore is offline: stop writes **through GitOps** (scale to zero in Git, otherwise self-heal will
restart the app), wait for the volume to be released, restore into a fresh volume with an isolated
maintenance process, verify, then start exactly one compatible app version. The CLI refuses when
the target database is in use, when it already exists (unless `--force`), or when the backup fails verification,
and it removes stale `-wal` and `-shm` files so an old journal can never be replayed over a restored file.
