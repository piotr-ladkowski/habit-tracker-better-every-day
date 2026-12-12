"""OpenTelemetry against a real local OTLP/HTTP receiver that decodes the protobuf payloads."""

from __future__ import annotations

import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from app.main import create_app
from app.telemetry import tracing
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from tests.conftest import A_EMAIL, Web, make_settings, provision

SECRET = "SYNTHETIC-SECRET-9f3a7c-do-not-leak"
TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
PARENT_ID = "b7ad6b7169203331"


class Receiver:
    def __init__(self) -> None:
        self.requests: list[tuple[str, bytes, str]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = self.rfile.read(int(self.headers.get("content-length", 0)))
                outer.requests.append((self.path, body, self.headers.get("content-type", "")))
                self.send_response(200)
                self.send_header("content-type", "application/x-protobuf")
                self.end_headers()
                self.wfile.write(b"")

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def spans(self):
        out = []
        for _, body, _ in self.requests:
            req = ExportTraceServiceRequest()
            req.ParseFromString(body)
            for rs in req.resource_spans:
                res = {a.key: a.value.string_value for a in rs.resource.attributes}
                for ss in rs.scope_spans:
                    for sp in ss.spans:
                        out.append((res, sp))
        return out

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def otel_env(monkeypatch):
    def configure(endpoint: str) -> None:
        for k, v in {
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_METRICS_EXPORTER": "none",
            "OTEL_LOGS_EXPORTER": "none",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_ENDPOINT": endpoint,
            "OTEL_EXPORTER_OTLP_TIMEOUT": "5",
            "OTEL_SERVICE_NAME": "better-every-day",
            "OTEL_TRACES_SAMPLER": "parentbased_traceidratio",
            "OTEL_TRACES_SAMPLER_ARG": "1",
            "OTEL_RESOURCE_ATTRIBUTES": "service.namespace=apps,deployment.environment.name=test,"
            "k8s.namespace.name=habits,k8s.pod.name=pod-1",
            "OTEL_PYTHON_FASTAPI_EXCLUDED_URLS": "healthz,readyz,metrics,static",
        }.items():
            monkeypatch.setenv(k, v)

    yield configure
    tracing.shutdown()


def boot(tmp_path):
    app = create_app(make_settings(tmp_path))
    return app


def test_spans_reach_collector_with_resource_parent_and_no_secrets(tmp_path, otel_env, capfd):
    rx = Receiver()
    otel_env(rx.url)
    app = boot(tmp_path)
    from fastapi.testclient import TestClient

    with TestClient(app):
        provision(app.state.db)
        w = Web(app, A_EMAIL)
        w.c.get("/healthz")
        w.c.get("/metrics")
        w.c.get("/static/app.css")
        r = w.c.get(
            f"/habits?token={SECRET}&q={SECRET}",
            headers={
                "traceparent": f"00-{TRACE_ID}-{PARENT_ID}-01",
                "x-api-key": SECRET,
                "Cf-Access-Jwt-Assertion": SECRET,
                "baggage": f"user={SECRET}",
                "Authorization": f"Bearer {SECRET}",
            },
        )
        assert r.status_code == 200
        w.c.get("/")
        tracing.provider.force_flush()
    rx.stop()

    assert rx.requests, "collector received nothing"
    assert all(p == "/v1/traces" for p, _, _ in rx.requests)
    assert all(ct.startswith("application/x-protobuf") for _, _, ct in rx.requests)
    spans = rx.spans()
    assert spans
    res, _ = spans[0]
    assert res["service.name"] == "better-every-day"
    assert res["service.namespace"] == "apps"
    assert res["k8s.namespace.name"] == "habits" and res["k8s.pod.name"] == "pod-1"

    names = {sp.name for _, sp in spans}
    assert not any("healthz" in n or "metrics" in n or "static" in n for n in names)  # excluded
    continued = [sp for _, sp in spans if sp.trace_id.hex() == TRACE_ID]
    assert continued and any(
        sp.parent_span_id.hex() == PARENT_ID for sp in continued
    )  # parent continuity
    assert not any(sp.name.endswith(("send", "receive")) for _, sp in spans)

    # privacy: nothing secret in any byte that left the process
    raw = b"".join(body for _, body, _ in rx.requests)
    assert SECRET.encode() not in raw
    strings = [sp.name for _, sp in spans]
    for res_attrs, sp in spans:
        strings += list(res_attrs.values())
        strings += [a.value.string_value for a in sp.attributes]
    assert not any(
        "token=" in x or "@" in x or "?" in x for x in strings
    )  # no URL query, no emails
    for _, sp in spans:
        keys = {a.key for a in sp.attributes}
        assert not keys & {
            "http.url",
            "url.full",
            "url.query",
            "http.target",
            "http.user_agent",
            "net.peer.ip",
            "client.address",
            "http.request.header.authorization",
        }
        assert len(sp.events) == 0

    out = capfd.readouterr()
    assert SECRET not in out.out and SECRET not in out.err  # logs
    assert SECRET not in app.state.metrics.render()[0].decode()  # metrics


def test_collector_outage_never_blocks_requests_or_shutdown(tmp_path, otel_env):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead = s.getsockname()[1]
    s.close()  # nothing listens here
    otel_env(f"http://127.0.0.1:{dead}")
    app = boot(tmp_path)
    from fastapi.testclient import TestClient

    with TestClient(app):
        provision(app.state.db)
        w = Web(app, A_EMAIL)
        t = time.perf_counter()
        for _ in range(20):
            assert w.c.get("/habits").status_code == 200
        assert time.perf_counter() - t < 3
        assert w.c.get("/readyz").status_code == 200  # a dead collector is not a readiness failure
    t = time.perf_counter()
    tracing.shutdown()
    assert time.perf_counter() - t < 4


def test_disabled_by_default_adds_no_tracer(tmp_path, monkeypatch):
    monkeypatch.delenv("OTEL_TRACES_EXPORTER", raising=False)
    tracing.shutdown()
    app = boot(tmp_path)
    from fastapi.testclient import TestClient

    with TestClient(app):
        assert tracing.enabled is False


def test_only_w3c_trace_context_is_propagated(tmp_path, otel_env):
    from opentelemetry.propagate import get_global_textmap

    rx = Receiver()
    otel_env(rx.url)
    boot(tmp_path)
    assert sorted(get_global_textmap().fields) == ["traceparent", "tracestate"]
    rx.stop()
