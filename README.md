# Better Every Day

A private habit, goal and recovery tracker for **two people**. The interface is in Polish; code,
comments and these docs are in English (the operator runbook is Polish).

It is built around one idea: *small things done regularly, and an easy way back after a miss*.
Today is the home page, logging is one tap with no confirmation dialogs, a miss is a fact
you can recover from rather than a failure, and unknown data is never counted as a success.

Habits can be ones you **build** (one tap: *Full* or *Minimum*) or ones you **quit** (*Clean*,
*Reduced* or *Slip*, with days since the last slip). Each habit can have an icon (a curated Lucide set
or any emoji) and a link, for example to a meditation video. The in-app **habit guide** (`/guide`)
explains each research or book idea and points to the field that implements it.

| | |
|---|---|
| Stack | Python 3.13, FastAPI + Uvicorn (one worker), Jinja2 + HTMX fragments, native CSS, a little vanilla JS, Chart.js and Lucide icons served locally (no CDN) |
| Data | SQLite (WAL, `synchronous=FULL`), SQLAlchemy 2 + Alembic, single writer |
| Identity | Cloudflare Access (Google) **and** the app validates the JWT on every request |
| Ops | OpenTelemetry traces (OTLP/HTTP), JSON logs, Prometheus `/metrics`, backup/restore CLI |
| Delivery | one container (UID 10001, read-only root), Kustomize bundle for a homelab, GitHub Actions image build |

## Documents

| Guide | For |
|---|---|
| [`docs/runbook.pl.md`](docs/runbook.pl.md) | **Operator runbook (Polish)**: Cloudflare Access, GitOps, secrets, verification, backup, restore, upgrades |
| [`deploy/homelab/app/README.md`](deploy/homelab/app/README.md) | The Kustomize bundle (Polish) |
| [`docs/scoring.md`](docs/scoring.md) | Exact scoring rules with worked examples, streaks, achievements |
| [`docs/methodology.md`](docs/methodology.md) | Research and book sources, and what is research vs. practice vs. a product choice |
| [`docs/configuration.md`](docs/configuration.md) | Every setting, CLI command and exit code |
| [`docs/security.md`](docs/security.md) | Threat model: JWT checks, identity binding, CSRF, CSP, container |
| [`docs/privacy.md`](docs/privacy.md) | Who can see what |
| [`docs/operations.md`](docs/operations.md) | Logs, metrics, traces, probes, backups, upgrades |
| [`docs/performance.md`](docs/performance.md) | Measured latency with three years of data |

## Quick start (local)

Requires [`uv`](https://docs.astral.sh/uv/) and nothing else (Python 3.13 is selected by `.python-version`).

```bash
uv sync                                   # install locked dependencies
export APP_ENV=development DEV_AUTH_ENABLED=true \
       APP_SECRET_KEY="local-development-only-key-0123456789" \
       DATABASE_PATH=./data/dev.sqlite3 \
       ALLOWED_EMAILS=demo.one@local.test,demo.two@local.test
uv run python -m app.cli provision-users --email demo.one@local.test --name Ala \
                                         --email demo.two@local.test --name Bartek
uv run python -m app.cli seed-demo --weeks 26      # optional: fake data for two people
uv run uvicorn app.main:create_app --factory --reload
# open http://localhost:8000   (switch person at /dev/login)
```

Docker Compose does the same with a separate local volume:

```bash
docker compose up --build
docker compose --profile seed run --rm seed        # optional demo data
```

Development auth exists only when `DEV_AUTH_ENABLED=true` **and** `APP_ENV` is not `production`.
In production the setting is refused at startup, `/dev/login` does not exist, and `seed-demo`
exits with code 3.

### Verify the scores yourself

`docs/scoring.md` has the worked examples. They are executable:

```bash
uv run pytest tests/test_scoring_core.py -v      # e.g. 4 Full + 3 Minimum -> Habit 78.57%, Consistency 100%
```

## Tests and checks

```bash
uv run ruff check . && uv run ruff format --check .
uv run pytest                                    # unit, integration, security, telemetry, persistence
uv run playwright install chromium               # once
uv run pytest -m e2e tests/e2e                   # real browser: desktop and phone profiles
uv run python scripts/benchmark.py --years 3     # latency with three years of data
```

### Results

Measured on 2026-12-12 on a Ryzen 7 8745H workstation (Linux 7.0), Python 3.13, Docker 29.8:

| Check | Result |
|---|---|
| Ruff lint and format | clean (89 files) |
| `pytest` (unit, integration, security, telemetry, persistence, contrast) | **195 passed** |
| Playwright, Chromium, desktop 1280x800 and Pixel 7 emulation | **53 passed, 1 skipped** (the phone-only touch-target test is skipped on the desktop profile by design) |
| Benchmark, 3 years of data (8,969 entries) | writes p95 **7.6 ms**; dashboard p95 **about 113 ms** (budgets 200 and 300 ms). See `docs/performance.md` |
| `pip-audit` on the locked runtime dependencies (51 packages) | no known vulnerabilities |
| Trivy on the image | 0 CRITICAL; 0 findings with an available fix. 47 HIGH Debian findings remain **with no upstream fix yet** (mostly util-linux tools the app never runs, plus `libsqlite3`). Re-scan when you rebuild |
| Image run non-root, read-only root, all caps dropped, persistent `/data` | UID 10001, writes only to `/data` and `/tmp`, probes OK, restart keeps data, clean `SIGTERM` exit 0 in 0.5 s |
| Backup streamed out of the running container, verified, restored, booted | passed |
| `kubectl kustomize deploy/homelab/app` (kubectl 1.33 image) + `kubeconform` (Kubernetes 1.33 and Gateway API schemas) | 5 resources valid; no Secret in the output; hashed ConfigMap reference and `OTEL_RESOURCE_ATTRIBUTES` match the contract exactly |
| Argo CD `Application`, `ImageUpdater`, maintenance Pod | schema-valid (kubeconform) |
| nginx site | `nginx -t` OK; run in front of a stub: HTTP to HTTPS redirect, `/healthz` `/readyz` `/metrics` return 404, other paths proxied with `Host`, `traceparent` and the Access header intact |
| Tracing against a local OTLP/HTTP receiver | protobuf spans decoded: resource attributes, parent continuity, probe/static exclusion, no URLs, queries or secrets, bounded behaviour with a dead collector |
| Contrast (computed from the CSS, light and dark, six accents) | every text pair at least 4.5:1; focus and control borders at least 3:1 |

### What was **not** verified

Be aware of these gaps before relying on the deployment:

* **Nothing was run against your cluster, Cloudflare or GHCR.** No real Access login, no real JWKS
  endpoint (tests use generated keys and a mocked key set), no Longhorn volume, no Cilium Gateway,
  no Argo CD sync, no real OpenTelemetry collector or Tempo/SigNoz, no Prometheus scrape. There was no
  local Kubernetes cluster, so manifests were rendered and schema-checked only.
* The GitHub Actions workflow and its pinned action SHAs were written and syntax-checked but **have not run on GitHub**.
* The `kubectl exec` backup and the maintenance-Pod restore in the runbook run the same CLI that was
  tested in the container; the `kubectl` wrappers themselves were not executed.
* Browser tests use **Chromium only**. Firefox and Safari were not tested. No screen reader was
  used; accessibility is covered by semantic markup, labels, keyboard and focus checks, and computed contrast.
* The Argo CD Image Updater manifest follows the published CRD schema, but the strategy name (`newest-build`
  as requested, `latest` in current documentation) must be confirmed against your installed version.
* Performance numbers come from a workstation, not your node.
* The research citations were verified against Crossref and Open Library. Two abstracts could not be
  retrieved, so no findings are quoted from them (see `docs/methodology.md`).

## Architecture decisions

* **Server-rendered HTML with HTMX fragments.** No SPA, no build step. A fragment carries
  `X-Bed-Fragment: 1`, and the client refuses to swap anything without it, so an expired Access login
  page can never be pasted into the UI. Saves show honest *pending / saved / failed* state with
  a retry button.
* **One pure scoring module** (`app/domain`), no SQL or HTTP inside. Every screen, challenge and export
  uses it, so numbers cannot disagree. Rules are *effective-dated immutable versions*, so editing a habit
  never rewrites history.
* **Unknown is not success.** Completeness is reported separately from the score. Wins, awards and
  season results need final evidence.
* **SQLite on purpose.** Two people, one writer, trivial backups with the Online Backup API. One replica,
  `Recreate`, one Uvicorn worker. Reads and writes use separate connection pools (`BEGIN` vs
  `BEGIN IMMEDIATE`), and a locked database yields a clear retryable 503, not a lost write.
* **Defense in depth for identity.** Access in front, JWT validation in the app, an own two-address
  allowlist, and `(iss, sub)` binding after the first login.
* **No inline script or style at all**, so the CSP is `script-src 'self'; style-src 'self'`. This was
  enforced by the browser tests: they fail on any console error or CSP violation (they found and
  fixed an inline-style violation and a chart-data bug caused by HTMX stripping `<script>` tags).
* **Migrations run at startup**, behind a verified pre-upgrade snapshot. A database from a newer
  version makes the app refuse to start.
* **Telemetry is allowlisted, not filtered.** Spans are rebuilt from a list of permitted fields and logs use a
  fixed field set, so a new field can never leak by accident.

## Repository layout

```
app/                  application (domain/ pure rules, services/ use cases, routes/, templates/, static/)
migrations/           Alembic migrations
scripts/              benchmark and icon-sprite builder
tests/                unit, integration, security, telemetry and e2e/ (Playwright)
docs/                 guides listed above
deploy/homelab/       app/ (Kustomize), argocd/, nginx/ (copy these into your GitOps and nginx repositories)
.github/workflows/    image.yaml
Dockerfile compose.yaml
```

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| App exits at start with `Invalid configuration: ...` | A setting is missing or a placeholder. The message names it without printing the value. `python -m app.cli check-config` |
| App exits with "schema is newer than..." | An older image is running against a newer database. Deploy the matching version, or restore the matching backup |
| 401 "Sesja wygasła" in the browser | Access session expired. Reload to log in again. Nothing was saved from the failed action |
| 401 straight from port-forward | Expected: no Access JWT. Probes (`/healthz`, `/readyz`) need none |
| 403 "Brak dostępu" after a successful Google login | The address is not in `ALLOWED_EMAILS`, or `provision-users` was not run, or the Google account changed (see `rebind-user`) |
| 400 on every page through the proxy | The proxy changed `Host`. It must reach the app as the public hostname from `APP_BASE_URL` |
| "Ta strona jest nieaktualna" on a save | CSRF/session mismatch (for example after changing `APP_SECRET_KEY`). Reload |
| "Baza jest chwilowo zajęta" | Another process holds the SQLite write lock. Nothing was saved. Retry. Check for a stuck maintenance Pod |
| Readiness stays false | `kubectl logs`: look for `startup_failed` and `migration_*` events |
| No traces | `OTEL_TRACES_EXPORTER=otlp`? Endpoint reachable? A dead collector is not an error for users. Check the pod logs for exporter warnings |

## Limitations

* Exactly two people. A third address is rejected at startup.
* One replica, one worker. There is no horizontal scaling and no failover: a node loss means downtime until
  the volume is re-attached.
* Dashboard cost grows with history (it is not cached). See `docs/performance.md`.
* No push notifications or reminders; the app does not send email.
* No in-app data deletion UI. Deleting a person is an operator action on the database and its backups.
* Backups are manual or scheduled by *you*, from outside the cluster (`docs/operations.md`).
* The Polish copy was written for this project and has not been reviewed by a second native reader.
