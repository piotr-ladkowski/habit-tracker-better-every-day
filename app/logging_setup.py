"""Single-line JSON logs on stdout. Only allowlisted fields are ever emitted."""

from __future__ import annotations

import json
import logging
import sys
import time
from contextvars import ContextVar

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)

# Fields that may appear in a log line. Anything else passed via ``extra`` is dropped, so a
# careless ``log.info("x", extra={"email": ...})`` cannot leak personal data.
ALLOWED_FIELDS = frozenset(
    {
        "event",
        "method",
        "route",
        "status",
        "duration_ms",
        "outcome",
        "category",
        "revision",
        "from_revision",
        "to_revision",
        "bytes",
        "path_kind",
        "reason",
        "count",
        "error_type",
        "backup_kind",
        "check",
        "version",
    }
)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        body: dict[str, object] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created))
            + f".{int(record.msecs):03d}Z",
            "level": record.levelname.lower(),
            "logger": record.name,
            "event": getattr(record, "event", None) or record.getMessage(),
        }
        for key in ALLOWED_FIELDS:
            if key != "event" and hasattr(record, key):
                body[key] = getattr(record, key)
        rid = request_id_var.get()
        if rid:
            body["request_id"] = rid
        try:  # trace correlation, when a span is active
            from opentelemetry import trace

            ctx = trace.get_current_span().get_span_context()
            if ctx.is_valid:
                body["trace_id"] = format(ctx.trace_id, "032x")
                body["span_id"] = format(ctx.span_id, "016x")
        except Exception:  # noqa: BLE001, S110 - telemetry must never break logging
            pass
        if record.exc_info:
            # Class name only: exception messages can contain SQL parameters or user text.
            body["error_type"] = record.exc_info[0].__name__ if record.exc_info[0] else "Error"
        return json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)


def configure_logging(level: str = "INFO", stream=None) -> None:
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers[:] = []
        lg.propagate = True
    logging.getLogger("uvicorn.access").disabled = True  # we log requests ourselves, sanitised
    for noisy in ("httpx", "alembic", "alembic.runtime.migration"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def log_event(name: str, level: int = logging.INFO, **fields: object) -> None:
    logging.getLogger("app").log(level, name, extra={"event": name, **fields})
