"""Cloudflare Access JWT validation and identity binding.

Cloudflare authenticates humans; this module independently validates every protected
request. Nothing here trusts a header other than the signed ``Cf-Access-Jwt-Assertion``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx
import jwt
from jwt import PyJWK
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import User

ALLOWED_ALGORITHMS = ["RS256"]
MAX_STALE_SECONDS = 24 * 3600  # keep verifying with known keys through a JWKS outage this long
FORBIDDEN_HEADER_PARAMS = ("jku", "x5u", "jwk", "x5c")  # never follow token-supplied keys


class AuthError(Exception):
    """Authentication failed. ``category`` is safe to log; ``public`` is safe to show."""

    def __init__(self, category: str, status: int = 401) -> None:
        super().__init__(category)
        self.category = category
        self.status = status


@dataclass(frozen=True)
class AccessClaims:
    iss: str
    sub: str
    email: str


JwksFetcher = Callable[[], dict]


def http_jwks_fetcher(settings: Settings) -> JwksFetcher:
    """Fetch keys *only* from the configured team domain; redirects are not followed."""
    url = settings.access_certs_url
    timeout = settings.jwks_timeout_seconds

    def fetch() -> dict:
        resp = httpx.get(url, timeout=timeout, follow_redirects=False)
        resp.raise_for_status()
        return resp.json()

    return fetch


class JwksCache:
    """Caches signing keys by ``kid``; bounded refreshes; survives short outages."""

    def __init__(
        self,
        fetcher: JwksFetcher,
        ttl: int = 3600,
        min_refresh: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetcher
        self._ttl = ttl
        self._min_refresh = min_refresh
        self._clock = clock
        self._keys: dict[str, PyJWK] = {}
        self._fetched_at: float | None = None
        self._last_attempt: float | None = None
        self._lock = threading.Lock()
        self.fetch_count = 0

    def _refresh(self) -> None:
        now = self._clock()
        self._last_attempt = now
        self.fetch_count += 1
        try:
            doc = self._fetch()
            keys = {}
            for jwk in doc.get("keys", []):
                if jwk.get("kty") == "RSA" and jwk.get("kid"):
                    keys[jwk["kid"]] = PyJWK(jwk)
            if not keys:
                raise ValueError("no usable keys")
        except Exception:  # noqa: BLE001 - outage handling below decides what happens
            return
        self._keys = keys
        self._fetched_at = now

    def get(self, kid: str) -> PyJWK:
        now = self._clock()
        with self._lock:
            fresh = self._fetched_at is not None and now - self._fetched_at < self._ttl
            if not fresh and self._may_attempt(now):
                self._refresh()
            if kid not in self._keys and self._may_attempt(self._clock()):
                self._refresh()  # unknown kid: rotation. Bounded by min_refresh.
            stale = self._fetched_at is None or self._clock() - self._fetched_at > MAX_STALE_SECONDS
            if stale:
                raise AuthError("jwks_unavailable", 503)
            key = self._keys.get(kid)
            if key is None:
                raise AuthError("unknown_kid")
            return key

    def _may_attempt(self, now: float) -> bool:
        return self._last_attempt is None or now - self._last_attempt >= self._min_refresh


class AccessVerifier:
    def __init__(self, settings: Settings, cache: JwksCache) -> None:
        self._issuer = settings.access_issuer
        self._aud = settings.cf_access_aud.strip()
        self._cache = cache

    def verify(self, token: str | None) -> AccessClaims:
        if not token:
            raise AuthError("missing_token")
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise AuthError("malformed_token") from exc
        if header.get("alg") not in ALLOWED_ALGORITHMS:
            raise AuthError("bad_algorithm")
        if any(p in header for p in FORBIDDEN_HEADER_PARAMS):
            raise AuthError("forbidden_header")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise AuthError("missing_kid")
        key = self._cache.get(kid)
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=ALLOWED_ALGORITHMS,
                audience=self._aud,
                issuer=self._issuer,
                leeway=30,
                options={"require": ["exp", "iat", "iss", "aud", "sub"], "verify_nbf": True},
            )
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("expired") from exc
        except jwt.ImmatureSignatureError as exc:
            raise AuthError("not_yet_valid") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthError("bad_issuer") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthError("bad_audience") from exc
        except jwt.InvalidSignatureError as exc:
            raise AuthError("bad_signature") from exc
        except jwt.MissingRequiredClaimError as exc:
            raise AuthError("missing_claim") from exc
        except jwt.PyJWTError as exc:
            raise AuthError("invalid_token") from exc
        return self._human_claims(claims)

    @staticmethod
    def _human_claims(claims: dict) -> AccessClaims:
        # Service tokens carry `common_name` and no human identity.
        if "common_name" in claims or claims.get("type") != "app":
            raise AuthError("service_identity", 403)
        sub = claims.get("sub")
        email = claims.get("email")
        if not isinstance(sub, str) or not sub.strip():
            raise AuthError("service_identity", 403)
        if not isinstance(email, str) or "@" not in email:
            raise AuthError("missing_email", 403)
        if claims.get("email_verified") is False:
            raise AuthError("email_unverified", 403)
        return AccessClaims(str(claims["iss"]), sub, email.strip().lower())


def resolve_identity(session: Session, claims: AccessClaims, allowed: list[str]) -> User:
    """Map verified claims to a provisioned user; bind ``(iss, sub)`` on first login.

    * the email must be on the app's own allowlist *and* provisioned
    * once bound, only the same ``(iss, sub)`` with the same email is accepted: an email
      change at the IdP never merges or takes over an existing identity
    * rebinding is a deliberate operator action (``rebind-user`` CLI)
    """
    if claims.email not in allowed:
        raise AuthError("not_allowed", 403)
    user = session.scalar(select(User).where(User.iss == claims.iss, User.sub == claims.sub))
    if user is not None:
        if user.email.lower() != claims.email:
            raise AuthError("identity_mismatch", 403)
        return user
    user = session.scalar(select(User).where(User.email == claims.email))
    if user is None:
        raise AuthError("not_provisioned", 403)
    if user.iss is not None or user.sub is not None:
        raise AuthError("identity_mismatch", 403)
    user.iss, user.sub = claims.iss, claims.sub
    return user  # caller commits the binding
