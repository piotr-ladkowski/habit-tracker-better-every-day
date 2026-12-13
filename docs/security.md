# Security model

## Trust boundary

```
browser -> Cloudflare Access (Google, two addresses) -> homelab-nginx -> Cilium Gateway -> app
```

Cloudflare Access is the front door, but **the application does not trust that traffic arrived
through it**. Every request to a protected route is authenticated again from the signed
`Cf-Access-Jwt-Assertion` header, so a request that reaches the Service directly (a
mis-routed Gateway, `kubectl port-forward`, another pod) is rejected with 401.

## JWT validation (`app/auth.py`)

* RS256 only. `none`, HS256 (algorithm confusion) and any other algorithm are refused.
* Headers that tell a verifier where to fetch keys (`jku`, `x5u`, `jwk`, `x5c`) are rejected.
  Keys come only from `https://<CF_ACCESS_TEAM_DOMAIN>/cdn-cgi/access/certs`.
* Required claims: `exp`, `iat`, `iss` (must equal `https://<team domain>`), `aud` (must contain
  `CF_ACCESS_AUD`), `sub` and `email`. `nbf` and `exp` are enforced with 30 seconds of clock-skew leeway.
* Service tokens (`common_name`, no `email`) and non-`app` token types are refused.
* The email must be on the app's **own** allowlist and the person must be provisioned. Access policy
  and the app allowlist are two independent locks.
* **Identity binding.** The first successful login binds `(iss, sub)` to the provisioned person.
  Afterwards only that pair is accepted, and the email in the token must still match. If someone's
  Google address changes, the app refuses rather than merging or taking over an identity.
  `rebind-user --yes` is the deliberate, audited way to reset it.
* **Key handling.** Keys are cached (`JWKS_CACHE_SECONDS`), an unknown `kid` triggers at most one
  refresh per `JWKS_MIN_REFRESH_SECONDS` (so random key ids cannot make the app hammer Cloudflare),
  an outage keeps already-known keys usable for up to 24 hours, then fails **closed** with 503.
  With no keys at all it fails closed immediately.
* Forged identity headers (`Cf-Access-Authenticated-User-Email` and similar) are ignored. There is no
  header or cookie bypass in production, and `DEV_AUTH_ENABLED` plus the `/dev/login` page are
  refused/unregistered when `APP_ENV=production` (tested).

## Request controls

| Control | Detail |
|---|---|
| Host | Only the host from `APP_BASE_URL` is accepted on application routes. `/healthz`, `/readyz` and `/metrics` accept any Host (kubelet and Prometheus use pod IPs) but answer **404** if the request carries `Cf-Connecting-IP`, `Cf-Ray` or `Cf-Access-Jwt-Assertion`, which marks it as public-edge traffic |
| CSRF | A signed token bound to the session id and the person, sent as `X-CSRF-Token` (HTMX) or a form field. Required on every state-changing method |
| Origin | `Origin` (or `Referer`) must equal the app origin. `Sec-Fetch-Site`, when present, must be `same-origin` or `none`. `Origin: null` is refused |
| Session cookie | `__Host-` prefixed and `Secure` over https, `HttpOnly`, `SameSite=Lax`. It carries only a random session id, not identity |
| Body size | 256 KiB cap, enforced before parsing |
| Response headers | CSP `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'; manifest-src 'self'`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`, restrictive `Permissions-Policy`, COOP and CORP `same-origin`. **No inline script, inline style or `eval`.** Verified in a real browser (console must stay empty) |
| Caching | Authenticated responses are `Cache-Control: private, no-store`. Only fingerprinted static files (`?v=hash`) are cached, immutably |
| API surface | OpenAPI, Swagger and ReDoc are disabled (404) |
| Output | Jinja2 autoescaping everywhere. User text is never marked safe. CSV exports neutralise formula injection (`=`, `+`, `-`, `@`) |
| Errors | Validation failures never echo submitted values back. Unhandled errors log the exception *class* only |
| Data access | Every query is scoped by owner. Guessing another person's id returns 404, identical to a missing record (tested for habits, entries, goals, pauses, exports) |
| Framework | HTMX is configured with `allowEval=false`, `allowScriptTags=false`, `selfRequestsOnly=true`, history cache off |

## Container

Non-root numeric user 10001, read-only root filesystem, all capabilities dropped,
`no-new-privileges`, no package manager in the image, only `/data` and a size-limited `/tmp` writable,
no Kubernetes API token mounted. Verified by running the image that way (see the README).
`pip-audit` of the locked runtime dependencies reports no known vulnerabilities. A Trivy image scan reports 0 CRITICAL and
no HIGH finding that has a fix available; the remaining HIGH findings are unfixed Debian packages
(mostly util-linux tools the app never runs). Re-scan and rebuild regularly.

## Known limits

* Anyone who can read the PVC or a backup can read all data: it is not encrypted at the application
  level. Encrypt off-cluster copies (see `docs/operations.md`).
* A person with access to the Kubernetes namespace can read the Secret.
* The two people can see what the app deliberately shares (`docs/privacy.md`); that is by design.
* Habit links are stored only as absolute `http(s)` URLs, rendered with
  `rel="noopener noreferrer nofollow"` and `target="_blank"`. `javascript:`, `data:` and relative
  URLs are refused, so a stored link cannot run script in another member's browser.
* Icons are either a name from a fixed list (an id in the bundled sprite) or a short emoji checked
  character by character; both are escaped like any other text.
* There is no rate limiting inside the app. Cloudflare Access is the gate, and a single-writer SQLite
  database bounds what an authenticated user can do.
