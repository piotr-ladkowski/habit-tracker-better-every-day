"""Browser tests run the real app under Uvicorn with a temporary database."""

from __future__ import annotations

import socket
import threading
import time
from datetime import timedelta

import pytest
import uvicorn
from app.config import Settings
from app.domain.dates import local_today
from app.main import create_app
from fastapi import FastAPI

from tests.conftest import A_EMAIL, B_EMAIL, provision

pytestmark = pytest.mark.e2e


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LiveServer:
    def __init__(self, tmp_path) -> None:
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        settings = Settings(
            app_env="test",
            database_path=str(tmp_path / "e2e.sqlite3"),
            app_base_url=self.url,
            app_secret_key="e2e-secret-key-0123456789abcdef",
            allowed_emails=f"{A_EMAIL},{B_EMAIL}",
            dev_auth_enabled=True,
        )
        self.settings = settings
        self.app: FastAPI = create_app(settings)
        self.server = uvicorn.Server(
            uvicorn.Config(
                self.app, host="127.0.0.1", port=self.port, log_level="warning", lifespan="on"
            )
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def start(self) -> None:
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)
        assert self.server.started, "server did not start"
        provision(self.app.state.db)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(5)


@pytest.fixture
def live(tmp_path):
    s = LiveServer(tmp_path)
    s.start()
    yield s
    s.stop()


@pytest.fixture(params=["desktop", "mobile"])
def profile(request):
    return request.param


@pytest.fixture
def make_page(browser, live, playwright, profile):
    """Factory for a page logged in as the given dev user, collecting console problems."""
    contexts = []
    problems: list[str] = []

    def factory(email: str = A_EMAIL, scheme: str = "light"):
        if profile == "mobile":
            kwargs = dict(playwright.devices["Pixel 7"])
        else:
            kwargs = {"viewport": {"width": 1280, "height": 800}}
        ctx = browser.new_context(
            locale="pl-PL", timezone_id="Europe/Warsaw", color_scheme=scheme, **kwargs
        )
        ctx.add_cookies([{"name": "bed_dev_email", "value": email, "url": live.url}])
        contexts.append(ctx)
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: problems.append(f"pageerror: {e}"))
        page.on(
            "console",
            lambda m: (
                m.type in ("error", "warning")
                and problems.append(f"console {m.type}: {m.text[:160]} @ {m.location}")
            ),
        )
        page.on(
            "requestfailed",
            lambda r: (
                problems.append(f"requestfailed: {r.url} {r.failure}")
                if "/static/" in r.url
                else None
            ),
        )
        return page

    factory.problems = problems
    yield factory
    for c in contexts:
        c.close()


@pytest.fixture
def today(live):
    return local_today("Europe/Warsaw")


@pytest.fixture
def backdate():
    return lambda days: timedelta(days=days)
