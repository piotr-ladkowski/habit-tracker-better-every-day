# Configuration reference

Settings come from environment variables and are validated at startup. In production the process
**refuses to start** (and says which setting is wrong, never echoing a value) when something is
missing, a placeholder, or unsafe. Run `python -m app.cli check-config` to validate without starting.

In the homelab bundle the non-secret values are in a generated, hashed ConfigMap (changing any
value rolls the Deployment) and the four sensitive ones in a Secret you create by hand.

| Variable | Source | Required | Default | Format and rules | Change takes effect |
|---|---|---|---|---|---|
| `APP_ENV` | ConfigMap | yes | `development` | `production`, `development` or `test` | restart |
| `APP_BASE_URL` | ConfigMap | yes | `http://localhost:8000` | Absolute URL. **Production: `https`, real hostname, identical to the Access hostname.** The host becomes the allowed `Host`, the origin the allowed CSRF `Origin`, and `https` makes cookies `Secure` | restart |
| `APP_TIMEZONE` | ConfigMap | no | `Europe/Warsaw` | IANA zone name. Default for new people; each person can set their own | restart |
| `DATABASE_PATH` | ConfigMap | yes | `./data/better-every-day.sqlite3` | File path on the persistent volume (`/data/...` in the image) | restart |
| `LOG_LEVEL` | ConfigMap | no | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | restart |
| `CF_ACCESS_TEAM_DOMAIN` | Secret | prod | none | `<team>.cloudflareaccess.com`. Jwks come from `https://<team>.cloudflareaccess.com/cdn-cgi/access/certs`; the token issuer must equal `https://<team>.cloudflareaccess.com`. Placeholders (`example.`, `REPLACE_ME`) are rejected | restart |
| `CF_ACCESS_AUD` | Secret | prod | none | The application's *Audience (AUD) tag*: 16-128 alphanumerics. Placeholders rejected. Tokens for other Access applications are refused | restart |
| `ALLOWED_EMAILS` | Secret | prod | none | Comma separated, case-insensitive, whitespace ignored, empty items ignored, duplicates collapsed. **A malformed item, a placeholder, or more than two addresses is an error** (a typo must never silently widen or narrow access) | restart |
| `APP_SECRET_KEY` | Secret | yes | none | Random, at least 32 characters in production (`openssl rand -hex 32`). Signs the session id and CSRF tokens | restart. Rotating it signs everyone out of their current page (one reload), no data is affected |
| `DEV_AUTH_ENABLED` | local only | no | `false` | **Refused in production.** Enables the cookie-based development identity and the `/dev/login` page | restart |
| `MAX_BODY_BYTES` | optional | no | `262144` | Request bodies above this are rejected with 413 before parsing | restart |
| `SQLITE_BUSY_TIMEOUT_MS` | optional | no | `5000` | How long a writer waits for the single SQLite write lock before answering 503 "try again" | restart |
| `JWKS_CACHE_SECONDS` | optional | no | `3600` | How long Cloudflare's signing keys are trusted before a refresh | restart |
| `JWKS_MIN_REFRESH_SECONDS` | optional | no | `60` | Minimum gap between key fetches. Bounds the fetch rate when tokens carry unknown key ids | restart |
| `JWKS_TIMEOUT_SECONDS` | optional | no | `3.0` | Timeout of the key fetch | restart |
| `CSRF_MAX_AGE_SECONDS` | optional | no | `2592000` (30 days, the session lifetime) | Lifetime of a CSRF token | restart |

## OpenTelemetry (standard SDK variables)

Tracing is **off** unless `OTEL_TRACES_EXPORTER=otlp`. The homelab ConfigMap sets:

```
OTEL_SERVICE_NAME=better-every-day
OTEL_TRACES_EXPORTER=otlp
OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-gateway-opentelemetry-collector.observability.svc.cluster.local:4318
OTEL_TRACES_SAMPLER=parentbased_traceidratio
OTEL_TRACES_SAMPLER_ARG=1.0
OTEL_EXPORTER_OTLP_TIMEOUT=5
OTEL_PYTHON_FASTAPI_EXCLUDED_URLS=healthz,readyz,metrics
OTEL_LOGS_EXPORTER=none
OTEL_METRICS_EXPORTER=none
```

* Use the **base** endpoint. The exporter appends `/v1/traces`.
* The timeout unit is **seconds** in the pinned SDK (1.46.x), checked in its source, so `5` is five seconds.
* Static assets are always excluded in code too (`healthz`, `readyz`, `metrics`, `static`), whatever the variable says.
* `OTEL_RESOURCE_ATTRIBUTES` is set on the container with the Downward API values (see the Deployment).
* A dead or slow collector never blocks a save, startup, readiness or shutdown (tested).

## Operator CLI

```
python -m app.cli check-config                      validate settings, print nothing secret
python -m app.cli migrate                           apply migrations (verified pre-upgrade backup first)
python -m app.cli provision-users --email a@x --name Ala --email b@x --name Bartek
python -m app.cli list-users
python -m app.cli rebind-user --email a@x --yes     forget the bound Access identity (deliberate)
python -m app.cli backup --to FILE [--keep N]       verified online snapshot
python -m app.cli backup --to - > file              stream a snapshot to stdout (no TTY)
python -m app.cli verify FILE                       integrity_check + foreign_key_check
python -m app.cli restore FILE [--db PATH] [--force]   offline restore, application stopped
python -m app.cli export-user --email a@x --format json|csv
python -m app.cli seed-demo [--weeks 26 | --years 3]   development only; refused in production
```

Exit codes: `0` success, `1` failure (verification or restore failed), `2` refused (bad usage, unsafe
state or missing confirmation), `3` refused because the environment is production.
Data goes to stdout, logs and human messages to stderr.
