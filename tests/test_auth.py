from __future__ import annotations

import time

import jwt
import pytest
from app import models as m
from app.auth import AccessVerifier, AuthError, JwksCache
from app.config import ConfigError
from app.main import create_app
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.conftest import A_EMAIL, B_EMAIL, Web, make_settings, provision
from tests.jwt_helpers import (
    AUD,
    HOST,
    ISSUER,
    TEAM,
    FakeJwks,
    KeyPair,
    claims,
    forged_hs256,
    token,
)

KEY = KeyPair("kid-1")


def prod_settings(tmp_path, **kw):
    return make_settings(
        tmp_path,
        app_env="production",
        app_base_url=f"https://{HOST}",
        cf_access_team_domain=TEAM,
        cf_access_aud=AUD,
        dev_auth_enabled=False,
        app_secret_key="p" * 40,
        **kw,
    )


@pytest.fixture
def jwks():
    return FakeJwks(KEY)


@pytest.fixture
def papp(tmp_path, jwks):
    app = create_app(prod_settings(tmp_path), jwks_fetcher=jwks)
    with TestClient(app):
        provision(app.state.db)
        yield app


def client(app, tok=None, **headers):
    h = dict(headers)
    if tok:
        h["Cf-Access-Jwt-Assertion"] = tok
    return TestClient(app, base_url=f"https://{HOST}", headers=h, follow_redirects=False)


def status(app, tok, path="/more", **hdr):
    return client(app, tok, **hdr).get(path).status_code


def test_valid_token_is_accepted_and_binds_identity(papp):
    assert status(papp, token(KEY)) == 200
    with papp.state.db.read() as s:
        u = s.scalar(select(m.User).where(m.User.email == A_EMAIL))
        assert (u.iss, u.sub) == (ISSUER, "user-sub-1")


def test_missing_token_is_401_and_never_a_redirect_or_login_page(papp):
    r = client(papp).get("/", headers={"hx-request": "true"})
    assert r.status_code == 401 and r.headers["x-bed-auth"] == "required"
    assert "location" not in r.headers


def test_forged_identity_headers_are_ignored(papp):
    r = client(papp, None, **{"Cf-Access-Authenticated-User-Email": A_EMAIL}).get("/")
    assert r.status_code == 401


@pytest.mark.parametrize("bad", ["", "garbage", "a.b.c", "x" * 40])
def test_malformed_tokens_rejected(papp, bad):
    assert status(papp, bad) == 401


def test_expired_and_premature_tokens(papp):
    now = int(time.time())
    assert status(papp, token(KEY, claims(exp=now - 120, iat=now - 600, nbf=now - 600))) == 401
    assert status(papp, token(KEY, claims(nbf=now + 600))) == 401
    assert status(papp, token(KEY, claims(exp=None))) == 401  # expiry is required


def test_wrong_signature_same_kid(papp):
    forged = KeyPair("kid-1")  # same kid, different key
    assert status(papp, token(forged)) == 401


def test_algorithm_confusion_and_none_are_rejected(papp):
    assert status(papp, forged_hs256(KEY.public_pem, claims(), "kid-1")) == 401
    none = jwt.encode(claims(), None, algorithm="none", headers={"kid": "kid-1"})
    assert status(papp, none) == 401


def test_issuer_audience_and_required_claims(papp):
    assert status(papp, token(KEY, claims(iss="https://evil.cloudflareaccess.com"))) == 401
    assert status(papp, token(KEY, claims(aud=["other-aud"]))) == 401
    assert status(papp, token(KEY, claims(sub=None))) == 401
    assert status(papp, token(KEY, claims(sub=""))) == 403  # empty subject is not a human
    assert status(papp, token(KEY, claims(email=None))) == 403


def test_service_tokens_and_non_app_types_are_rejected(papp):
    svc = claims(email=None, sub="", common_name="ci-client-id.access")
    assert status(papp, token(KEY, svc)) == 403
    assert status(papp, token(KEY, claims(common_name="x"))) == 403
    assert status(papp, token(KEY, claims(type="org"))) == 403


def test_allowlist_is_enforced_after_valid_signature(papp):
    assert status(papp, token(KEY, claims(email="stranger@test.local", sub="s9"))) == 403
    assert status(papp, token(KEY, claims(email=A_EMAIL.upper()))) == 200  # case-insensitive


def test_token_supplied_key_urls_are_never_followed(papp, jwks):
    tok = token(KEY, headers={"jku": "https://evil.test/keys", "x5u": "https://evil.test/c"})
    before = jwks.fetches
    assert status(papp, tok) == 401
    assert jwks.fetches == before  # nothing fetched on behalf of the token


def test_keys_are_cached_not_fetched_per_request(papp, jwks):
    c = client(papp, token(KEY))
    for _ in range(5):
        assert c.get("/more").status_code == 200
    assert jwks.fetches == 1


def test_key_rotation_unknown_kid_triggers_one_bounded_refresh(tmp_path):
    new = KeyPair("kid-2")
    jwks = FakeJwks(KEY)
    clock = [1000.0]
    cache = JwksCache(jwks, ttl=3600, min_refresh=60, clock=lambda: clock[0])
    settings = prod_settings(tmp_path)
    v = AccessVerifier(settings, cache)
    assert v.verify(token(KEY)).email == A_EMAIL
    jwks.keys = [KEY, new]  # operator rotates in a new key
    with pytest.raises(AuthError):  # refresh refused: still inside the minimum interval
        v.verify(token(new))
    assert jwks.fetches == 1
    clock[0] += 61
    assert v.verify(token(new)).email == A_EMAIL
    assert jwks.fetches == 2
    # an attacker spraying unknown kids cannot force a fetch per request
    for i in range(20):
        with pytest.raises(AuthError):
            v.verify(token(KeyPair(f"rand-{i}")))
    assert jwks.fetches <= 3


def test_jwks_outage_uses_cached_keys_then_fails_closed(tmp_path):
    jwks = FakeJwks(KEY)
    clock = [0.0]
    v = AccessVerifier(
        prod_settings(tmp_path), JwksCache(jwks, ttl=100, min_refresh=10, clock=lambda: clock[0])
    )
    assert v.verify(token(KEY))
    jwks.fail = True
    clock[0] += 500  # cache expired and the endpoint is down: known keys keep working
    assert v.verify(token(KEY))
    clock[0] += 25 * 3600  # far too stale: fail closed
    with pytest.raises(AuthError) as ei:
        v.verify(token(KEY))
    assert ei.value.category == "jwks_unavailable" and ei.value.status == 503


def test_no_keys_at_all_fails_closed(tmp_path):
    jwks = FakeJwks(KEY)
    jwks.fail = True
    v = AccessVerifier(prod_settings(tmp_path), JwksCache(jwks))
    with pytest.raises(AuthError) as ei:
        v.verify(token(KEY))
    assert ei.value.status == 503


def test_identity_binding_rules(papp):
    assert status(papp, token(KEY, claims(sub="sub-A"))) == 200  # first login binds
    assert status(papp, token(KEY, claims(sub="sub-A"))) == 200
    # same allowed address but a different Access subject must not take over
    assert status(papp, token(KEY, claims(sub="sub-OTHER"))) == 403
    # the bound subject now claims the other person's email: never merge identities
    assert status(papp, token(KEY, claims(sub="sub-A", email=B_EMAIL))) == 403
    with papp.state.db.read() as s:
        assert s.scalar(select(m.User.sub).where(m.User.email == B_EMAIL)) is None


def test_rebinding_is_a_deliberate_operator_action(papp, tmp_path, monkeypatch):
    assert status(papp, token(KEY, claims(sub="sub-A"))) == 200
    from app import cli

    monkeypatch.setenv("DATABASE_PATH", papp.state.settings.database_path)
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("APP_SECRET_KEY", "x" * 32)
    monkeypatch.setenv("ALLOWED_EMAILS", f"{A_EMAIL},{B_EMAIL}")
    from app.config import get_settings

    get_settings.cache_clear()
    assert cli.main(["rebind-user", "--email", A_EMAIL]) == 2  # refuses without --yes
    assert cli.main(["rebind-user", "--email", A_EMAIL, "--yes"]) == 0
    get_settings.cache_clear()
    assert status(papp, token(KEY, claims(sub="sub-NEW"))) == 200


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/"),
        ("get", "/dashboard/body"),
        ("get", "/analytics/section/trend"),
        ("get", "/export/data.json"),
        ("get", "/export/habits.csv"),
        ("post", "/entries/1"),
        ("post", "/review/resolve"),
        ("post", "/pauses/preview"),
    ],
)
def test_every_protected_route_validates_the_jwt_even_when_called_directly(papp, method, path):
    c = client(papp)  # as if calling the Service directly, bypassing Cloudflare
    r = getattr(c, method)(path, headers={"hx-request": "true"})
    assert r.status_code == 401, (method, path, r.status_code)


def test_probes_and_metrics_need_no_token_but_ignore_edge_traffic(papp):
    c = client(papp)
    assert c.get("/healthz", headers={"host": "10.1.2.3:8000"}).status_code == 200
    assert c.get("/readyz", headers={"host": "10.1.2.3:8000"}).status_code == 200
    assert c.get("/metrics", headers={"host": "10.1.2.3:8000"}).status_code == 200
    for hdr in ({"Cf-Connecting-IP": "1.2.3.4"}, {"Cf-Ray": "abc"}):
        assert c.get("/metrics", headers=hdr).status_code == 404
        assert c.get("/healthz", headers=hdr).status_code == 404


def test_application_routes_keep_the_strict_host_check(papp):
    c = client(papp, token(KEY))
    assert c.get("/more", headers={"host": "10.1.2.3:8000"}).status_code == 400
    assert c.get("/more", headers={"host": "evil.test"}).status_code == 400
    assert c.get("/more").status_code == 200


def test_production_refuses_unsafe_configuration(tmp_path):
    ok = dict(
        app_env="production",
        app_base_url=f"https://{HOST}",
        cf_access_team_domain=TEAM,
        cf_access_aud=AUD,
        app_secret_key="p" * 40,
        dev_auth_enabled=False,
        allowed_emails=f"{A_EMAIL},{B_EMAIL}",
        database_path=str(tmp_path / "x.db"),
    )
    from app.config import Settings

    Settings(**ok).validate_runtime()
    for bad in (
        dict(dev_auth_enabled=True),
        dict(cf_access_aud="REPLACE_ME"),
        dict(cf_access_aud=""),
        dict(cf_access_team_domain="example.cloudflareaccess.com"),
        dict(cf_access_team_domain="evil.com"),
        dict(app_secret_key="short"),
        dict(app_secret_key="REPLACE_ME" * 5),
        dict(app_base_url="http://habits.mytest.org"),
        dict(app_base_url="https://habits.example.com"),
        dict(allowed_emails=""),
        dict(allowed_emails="one@example.com,two@example.com"),
    ):
        with pytest.raises(ConfigError) as ei:
            Settings(**{**ok, **bad}).validate_runtime()
        assert "p" * 40 not in str(ei.value)  # never echoes secret values
    with pytest.raises(ConfigError):  # a malformed allowlist is an error, not a silent narrowing
        Settings(**{**ok, "allowed_emails": "not-an-address"}).validate_runtime()


def test_allowed_emails_parsing_is_explicit():
    from app.config import parse_allowed_emails

    assert parse_allowed_emails(" A@x.org ,b@Y.org,, a@x.org") == ["a@x.org", "b@y.org"]
    assert parse_allowed_emails("") == []
    with pytest.raises(ValueError):
        parse_allowed_emails("a@x.org b@y.org")
    with pytest.raises(ValueError):
        parse_allowed_emails("not-an-email")


def test_dev_auth_cannot_be_turned_on_in_production_even_by_cookie(papp):
    c = client(papp)
    c.cookies.set("bed_dev_email", A_EMAIL)
    assert c.get("/more").status_code == 401


def test_demo_seeding_refused_in_production(tmp_path, monkeypatch, capsys):
    from app import cli
    from app.config import get_settings

    for k, v in dict(
        APP_ENV="production",
        APP_BASE_URL=f"https://{HOST}",
        CF_ACCESS_TEAM_DOMAIN=TEAM,
        CF_ACCESS_AUD=AUD,
        APP_SECRET_KEY="p" * 40,
        ALLOWED_EMAILS=f"{A_EMAIL},{B_EMAIL}",
        DATABASE_PATH=str(tmp_path / "x.db"),
        DEV_AUTH_ENABLED="false",
    ).items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    assert cli.main(["seed-demo"]) == 3
    assert "refused" in capsys.readouterr().err
    get_settings.cache_clear()
    monkeypatch.setenv("DEV_AUTH_ENABLED", "true")
    get_settings.cache_clear()
    assert cli.main(["check-config"]) == 2  # dev auth in production
    get_settings.cache_clear()


def test_web_helper_unused_import_guard():
    assert Web


def test_dev_login_page_exists_only_outside_production(papp, tmp_path):
    assert client(papp).get("/dev/login").status_code == 404
    assert client(papp).post("/dev/login", data={"email": A_EMAIL}).status_code in (404, 405)
    (tmp_path / "dev").mkdir()
    app = create_app(make_settings(tmp_path / "dev"))
    with TestClient(app, base_url="http://testserver", follow_redirects=False) as c:
        provision(app.state.db)
        check_dev_login(c)


def check_dev_login(c):
    page = c.get("/dev/login")
    assert page.status_code == 200 and A_EMAIL in page.text and B_EMAIL in page.text
    r = c.post("/dev/login", data={"email": B_EMAIL}, headers={"Origin": "http://testserver"})
    assert r.status_code == 303 and "bed_dev_email=" in r.headers["set-cookie"]
    assert (
        c.post(
            "/dev/login",
            data={"email": "stranger@test.local"},
            headers={"Origin": "http://testserver"},
        ).status_code
        == 400
    )
    assert (
        c.post(
            "/dev/login", data={"email": A_EMAIL}, headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )
    assert "Bartek" in c.get("/more").text  # the cookie really switched identity
