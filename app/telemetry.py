"""OpenTelemetry tracing (OTLP/HTTP) and bounded-cardinality Prometheus metrics.

Privacy: spans are rebuilt from an allowlist before export. Automatic instrumentation adds
raw URLs, query strings, client addresses and exception text; none of that leaves the pod.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Sequence
from contextlib import contextmanager

from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest
from prometheus_client.exposition import CONTENT_TYPE_LATEST

from app.config import Settings

log = logging.getLogger("app.telemetry")

ALLOWED_SPAN_ATTRIBUTES = frozenset(
    {
        "http.request.method",
        "http.method",
        "http.route",
        "http.response.status_code",
        "http.status_code",
        "url.scheme",
        "http.scheme",
        "network.protocol.version",
        "app.operation",
        "app.outcome",
        "error.type",
    }
)
EXCLUDED_URLS = "healthz,readyz,metrics,static"


class Metrics:
    """Request rate, errors and latency with bounded labels: method, route template, class."""

    def __init__(self) -> None:
        self.registry = CollectorRegistry()
        self.requests = Counter(
            "bed_http_requests_total",
            "HTTP requests",
            ["method", "route", "status_class"],
            registry=self.registry,
        )
        self.latency = Histogram(
            "bed_http_request_duration_seconds",
            "HTTP request latency",
            ["method", "route"],
            registry=self.registry,
            buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2.5, 5),
        )
        self.save_failures = Counter(
            "bed_save_failures_total", "Writes that failed", ["reason"], registry=self.registry
        )

    def observe(self, method: str, route: str, status: int, seconds: float) -> None:
        method = method if method in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"} else "OTHER"
        self.requests.labels(method, route, f"{status // 100}xx").inc()
        self.latency.labels(method, route).observe(seconds)

    def render(self) -> tuple[bytes, str]:
        return generate_latest(self.registry), CONTENT_TYPE_LATEST


try:  # OpenTelemetry is a hard dependency, but keep import errors from breaking startup
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
    from opentelemetry.sdk.trace.export import (
        BatchSpanProcessor,
        SpanExporter,
        SpanExportResult,
    )

    class SanitizingExporter(SpanExporter):
        """Delegates to a real exporter after reducing every span to allowlisted fields."""

        def __init__(self, inner: SpanExporter) -> None:
            self._inner = inner

        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            return self._inner.export([self._clean(s) for s in spans])

        @staticmethod
        def _clean(span: ReadableSpan) -> ReadableSpan:
            attrs = {
                k: v for k, v in (span.attributes or {}).items() if k in ALLOWED_SPAN_ATTRIBUTES
            }
            status = span.status
            if status is not None and status.description:
                from opentelemetry.trace.status import Status

                status = Status(status.status_code)  # drop free-text description
            return ReadableSpan(
                name=span.name,
                context=span.context,
                parent=span.parent,
                resource=span.resource,
                attributes=attrs,
                events=(),  # exception events carry messages and stack traces
                links=(),
                kind=span.kind,
                status=status,
                start_time=span.start_time,
                end_time=span.end_time,
                instrumentation_scope=span.instrumentation_scope,
            )

        def shutdown(self) -> None:
            self._inner.shutdown()

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return self._inner.force_flush(timeout_millis)

except ImportError:  # pragma: no cover
    trace = None


class Tracing:
    """Owns the tracer provider; ``enabled`` is false unless OTEL_TRACES_EXPORTER=otlp."""

    def __init__(self) -> None:
        self.provider: TracerProvider | None = None
        self.enabled = False

    def setup(self, settings: Settings, app, exporter: SpanExporter | None = None) -> None:
        """Initialise once. ``exporter`` lets tests capture spans without a network."""
        wanted = os.environ.get("OTEL_TRACES_EXPORTER", settings.otel_traces_exporter).lower()
        if exporter is None and wanted != "otlp":
            return
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        from opentelemetry.propagate import set_global_textmap
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        # Continue only W3C traceparent from the upstream proxy; ignore baggage entirely.
        set_global_textmap(TraceContextTextMapPropagator())
        # Resource.create() reads OTEL_SERVICE_NAME and OTEL_RESOURCE_ATTRIBUTES.
        resource = Resource.create({})
        provider = TracerProvider(resource=resource)  # sampler comes from OTEL_TRACES_SAMPLER*
        if exporter is None:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter()  # endpoint, timeout and protocol come from OTEL_*
        provider.add_span_processor(
            BatchSpanProcessor(
                SanitizingExporter(exporter),
                max_queue_size=512,
                max_export_batch_size=128,
                schedule_delay_millis=2000,
                export_timeout_millis=5000,
            )
        )
        configured = os.environ.get("OTEL_PYTHON_FASTAPI_EXCLUDED_URLS", "")
        # Probes, scrapes and static assets never become spans, whatever the environment says.
        excluded = ",".join(
            sorted({x.strip() for x in (configured + "," + EXCLUDED_URLS).split(",") if x.strip()})
        )
        FastAPIInstrumentor.instrument_app(
            app, tracer_provider=provider, excluded_urls=excluded, exclude_spans=["receive", "send"]
        )
        self.provider = provider
        self.enabled = True
        log.info("tracing enabled", extra={"event": "tracing_enabled"})

    def shutdown(self, timeout: float = 3.0) -> None:
        """Flush and stop without ever blocking process termination for long."""
        if not self.provider:
            return
        t = threading.Thread(target=self.provider.shutdown, daemon=True)
        t.start()
        t.join(timeout)
        self.provider = None
        self.enabled = False

    def tracer(self):
        if self.provider is not None:
            return self.provider.get_tracer("better-every-day")
        return trace.get_tracer("better-every-day") if trace else None


tracing = Tracing()


@contextmanager
def span(name: str, **attrs: str):
    """A small, privacy-safe business span. Attributes must be allowlisted keys."""
    tracer = tracing.tracer()
    if tracer is None or not tracing.enabled:
        yield None
        return
    with tracer.start_as_current_span(name) as sp:
        sp.set_attribute("app.operation", name)
        for k, v in attrs.items():
            sp.set_attribute(k, v)
        yield sp
