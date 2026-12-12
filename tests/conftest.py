from __future__ import annotations

import re
import warnings
from datetime import date

import pytest
from fastapi.testclient import TestClient

warnings.filterwarnings("ignore", message=".*httpx.*")

from app import models as m  # noqa: E402
from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services import accounts  # noqa: E402

A_EMAIL = "ala@test.local"
B_EMAIL = "bartek@test.local"


def make_settings(tmp_path, **kw) -> Settings:
    base = dict(
        app_env="test",
        database_path=str(tmp_path / "t.sqlite3"),
        app_secret_key="test-secret-key-0123456789abcdef",
        app_base_url="http://testserver",
        allowed_emails=f"{A_EMAIL},{B_EMAIL}",
        dev_auth_enabled=True,
    )
    base.update(kw)
    return Settings(**base)


def provision(db, emails=(A_EMAIL, B_EMAIL), names=("Ala", "Bartek")):
    with db.write() as s:
        for i, (e, n) in enumerate(zip(emails, names, strict=True)):
            s.add(
                m.User(
                    email=e,
                    display_name=n,
                    initials=accounts.initials_of(n),
                    accent=["blue", "orange"][i],
                    timezone="Europe/Warsaw",
                )
            )


class Web:
    """A browser-like client: dev-auth identity, session cookie and CSRF handling."""

    def __init__(self, app, email: str | None, base_url="http://testserver", headers=None) -> None:
        self.base_url = base_url
        self.c = TestClient(app, base_url=base_url, follow_redirects=False, headers=headers or {})
        if email:
            self.c.cookies.set("bed_dev_email", email)
        self.csrf = ""
        if email or headers:
            self.refresh()

    def refresh(self) -> str:
        r = self.c.get("/more")
        m_ = re.search(r'X-CSRF-Token": "([^"]+)"', r.text)
        assert m_, r.text[:300]
        self.csrf = m_.group(1)
        return self.csrf

    def get(self, path, **kw):
        return self.c.get(path, **kw)

    def post(self, path, data=None, htmx=True, **kw):
        headers = {"X-CSRF-Token": self.csrf, "Origin": self.base_url}
        if htmx:
            headers["HX-Request"] = "true"
        headers.update(kw.pop("headers", {}))
        return self.c.post(path, data=data or {}, headers=headers, **kw)


@pytest.fixture
def settings(tmp_path):
    return make_settings(tmp_path)


@pytest.fixture
def app(settings):
    application = create_app(settings)
    with TestClient(application):  # runs lifespan: migrations + readiness
        provision(application.state.db)
        yield application


@pytest.fixture
def ala(app):
    return Web(app, A_EMAIL)


@pytest.fixture
def bartek(app):
    return Web(app, B_EMAIL)


def make_habit(web: Web, name="Medytacja", **fields):
    data = {
        "name": name,
        "schedule": "daily",
        "weight": "4",
        "minimum_text": "1 minuta",
        "full_text": "15 minut",
        "stage": "building",
        "visibility": "shared",
        "min_credit_pct": "50",
        "target_n": "1",
        **fields,
    }
    r = web.post("/habits", data, htmx=False)
    assert r.status_code == 303, r.text[:500]
    return r


def today_local(app) -> date:
    from app.domain.dates import local_today

    return local_today("Europe/Warsaw")
