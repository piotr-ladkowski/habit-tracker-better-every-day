"""Validated settings. Production refuses placeholder or unsafe auth configuration."""

from __future__ import annotations

import re
from functools import lru_cache
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PLACEHOLDER_RE = re.compile(r"(replace_me|changeme|example\.com|example\.org|^$)", re.I)
EMAIL_RE = re.compile(r"^[^@\s,]+@[^@\s,]+\.[^@\s,]+$")


class ConfigError(RuntimeError):
    """Raised for unsafe or incomplete configuration. Never includes secret values."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = "development"  # production | development | test
    app_base_url: str = "http://localhost:8000"
    app_timezone: str = "Europe/Warsaw"
    database_path: str = "./data/better-every-day.sqlite3"
    log_level: str = "INFO"

    cf_access_team_domain: str = ""
    cf_access_aud: str = ""
    allowed_emails: str = ""
    app_secret_key: str = ""

    # Development-only authentication override. Refused in production.
    dev_auth_enabled: bool = False

    max_body_bytes: int = Field(default=256 * 1024, ge=1024)
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=100)
    jwks_cache_seconds: int = Field(default=3600, ge=60)
    jwks_min_refresh_seconds: int = Field(default=60, ge=1)
    jwks_timeout_seconds: float = Field(default=3.0, gt=0)
    csrf_max_age_seconds: int = Field(default=30 * 24 * 3600, ge=60)

    otel_traces_exporter: str = "none"

    @field_validator("app_env")
    @classmethod
    def _env(cls, v: str) -> str:
        v = v.strip().lower()
        if v not in {"production", "development", "test"}:
            raise ValueError("APP_ENV must be production, development or test")
        return v

    @field_validator("app_timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("APP_TIMEZONE is not a valid IANA timezone") from exc
        return v

    @field_validator("log_level")
    @classmethod
    def _level(cls, v: str) -> str:
        v = v.strip().upper()
        if v not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL invalid")
        return v

    # -- derived -----------------------------------------------------------
    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def base_host(self) -> str:
        return (urlsplit(self.app_base_url).hostname or "").lower()

    @property
    def base_origin(self) -> str:
        parts = urlsplit(self.app_base_url)
        return f"{parts.scheme}://{parts.netloc}".lower()

    @property
    def cookie_secure(self) -> bool:
        return self.app_base_url.lower().startswith("https://")

    @property
    def allowed_email_list(self) -> list[str]:
        return parse_allowed_emails(self.allowed_emails)

    @property
    def access_issuer(self) -> str:
        return f"https://{self.cf_access_team_domain.strip().lower()}"

    @property
    def access_certs_url(self) -> str:
        return f"{self.access_issuer}/cdn-cgi/access/certs"

    def allowed_hosts(self) -> set[str]:
        hosts = {self.base_host}
        if not self.is_production:
            hosts |= {"localhost", "127.0.0.1", "testserver"}
        return {h for h in hosts if h}

    def validate_runtime(self) -> None:
        """Fail fast on missing or unsafe settings. Messages never contain values."""
        problems: list[str] = []
        scheme = urlsplit(self.app_base_url).scheme
        if scheme not in {"http", "https"} or not self.base_host:
            problems.append("APP_BASE_URL must be an absolute http(s) URL")
        if self.is_production:
            if scheme != "https":
                problems.append("APP_BASE_URL must use https in production")
            if self.dev_auth_enabled:
                problems.append("DEV_AUTH_ENABLED must not be set in production")
            if PLACEHOLDER_RE.search(self.base_host or ""):
                problems.append("APP_BASE_URL still contains a placeholder host")
            team = self.cf_access_team_domain.strip().lower()
            if not re.fullmatch(r"[a-z0-9-]+\.cloudflareaccess\.com", team):
                problems.append("CF_ACCESS_TEAM_DOMAIN must look like <team>.cloudflareaccess.com")
            if (
                PLACEHOLDER_RE.search(team)
                or team.startswith(("example.", "your-", "team."))
                or "REPLACE_ME" in self.cf_access_aud.upper()
            ):
                problems.append("CF_ACCESS_TEAM_DOMAIN/CF_ACCESS_AUD contain placeholders")
            if not re.fullmatch(r"[A-Za-z0-9]{16,128}", self.cf_access_aud.strip()):
                problems.append("CF_ACCESS_AUD must be the application audience tag")
            if len(self.app_secret_key) < 32 or PLACEHOLDER_RE.search(self.app_secret_key):
                problems.append("APP_SECRET_KEY must be a random value of at least 32 characters")
            try:
                emails = self.allowed_email_list
            except ValueError:
                emails = []
            if len(emails) < 1 or any(PLACEHOLDER_RE.search(e) for e in emails):
                problems.append("ALLOWED_EMAILS must list real addresses (no placeholders)")
        else:
            if len(self.app_secret_key) < 16:
                problems.append("APP_SECRET_KEY must be at least 16 characters")
        try:
            if len(self.allowed_email_list) > 2:
                problems.append(
                    "ALLOWED_EMAILS may list at most two addresses (this is a two-person app)"
                )
        except ValueError:
            problems.append("ALLOWED_EMAILS is malformed")
        if problems:
            raise ConfigError("Invalid configuration: " + "; ".join(problems))


def parse_allowed_emails(raw: str) -> list[str]:
    """Comma separated, whitespace tolerant, case-insensitive, de-duplicated, order kept.

    Empty items are ignored. Any item that is not a plain address is an error: a typo here
    must never silently widen or narrow the allowlist.
    """
    seen: list[str] = []
    for item in raw.split(","):
        email = item.strip().lower()
        if not email:
            continue
        if not EMAIL_RE.match(email):
            raise ValueError("malformed address in ALLOWED_EMAILS")
        if email not in seen:
            seen.append(email)
    return seen


@lru_cache
def get_settings() -> Settings:
    return Settings()
