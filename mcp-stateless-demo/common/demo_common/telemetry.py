from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from opentelemetry import metrics, trace
from opentelemetry.exporter.otlp.proto.grpc._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator


_requested_trace_id: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "stateless_demo_requested_trace_id", default=None
)
_configured: "Telemetry | None" = None

# Request paths that are pure infrastructure chatter: kubelet probes, the UI polling
# its status tiles, and static assets. They stay on the access logger but are demoted
# to DEBUG so the default INFO stream only carries real traffic and MCP calls.
_QUIET_PATHS_DEFAULT = "/health,/metrics,/static,/favicon.ico,/api/system"

# Libraries that log routine successes at INFO. httpx alone emits a line for every
# health check the agent makes against the two servers, Jaeger, and the Collector.
_QUIET_LOGGERS = (
    "asyncio",
    "httpcore",
    "httpx",
    "httpx2",
    "kubernetes_asyncio",
    "opentelemetry",
    "python_multipart",
    "sse_starlette",
    "urllib3",
    "watchfiles",
)


# Console field presentation. The demo reads these lines aloud, so the names are short
# and the order is the order a viewer asks about them: what call, which tool, which Pod.
_FIELD_NAMES = {
    "http_request_method": "http",
    "http_status_code": "status",
    "item_count": "items",
    "jsonrpc_id": "id",
    "k8s_resource_type": "resource",
    "mcp_method": "method",
    "mcp_protocol_version": "version",
    "mcp_session_id_issued": "session_issued",
    "mcp_session_id_present": "session",
    "mcp_tool_arguments": "args",
    "mcp_tool_name": "tool",
    "negotiated_version": "version",
    "protocol_path": "protocol",
    "run_event": "event",
    "run_id": "run",
    "session_id_present": "session",
    "tool_arguments": "args",
    "tool_count": "tools",
    "url_path": "path",
}
_FIELD_ORDER = (
    "run_event",
    "protocol_path",
    "mcp_method",
    "jsonrpc_id",
    "mcp_tool_name",
    "tool",
    "mcp_tool_arguments",
    "tool_arguments",
    "mcp_protocol_version",
    "negotiated_version",
    "mcp_session_id_present",
    "session_id_present",
    "mcp_session_id_issued",
    "serving_pod",
    "serving_pods",
    "k8s_resource_type",
    "url_path",
    "item_count",
    "tool_count",
    "http_request_method",
    "http_status_code",
    "duration_ms",
    "finish_reason",
    "decision",
    "iterations",
    "tool_calls",
    "run_id",
    "question",
    "validation_error",
    "error",
)
# Correlation IDs belong in Jaeger, not on a projector. JSON mode still carries them.
_HIDDEN_FIELDS = frozenset(
    {
        "http_url",
        "k8s_namespace_name",
        "k8s_pod_name",
        "mcp_direction",
        "run_phase",
        "serving_pod_count",
        "span_id",
        "trace_id",
    }
)

# Widest routine verb is "notifications/initialized"; it is the one legacy-path line
# allowed to overflow rather than pushing every other column right.
_VERB_WIDTH = 18
_ARROWS = {"recv": "→", "send": "←", "request": "→", "response": "←"}

_DIM = "\033[2m"
_MCP = "\033[32m"
_VERB = "\033[1;32m"
_PHASE = "\033[35m"
_LEVEL_COLORS = {"WARNING": "\033[33m", "ERROR": "\033[31m", "CRITICAL": "\033[31m"}
# Five characters keeps every column aligned regardless of level.
_LEVEL_NAMES = {"WARNING": "WARN", "CRITICAL": "CRIT"}
_COLOR = os.environ.get("LOG_COLOR", "auto").strip().lower()
_USE_COLOR = _COLOR in {"1", "true", "always", "yes"} or (_COLOR == "auto" and sys.stdout.isatty())


def _paint(text: str, color: str) -> str:
    return f"{color}{text}\033[0m" if color and _USE_COLOR else text


def _service() -> str:
    name = os.environ.get("OTEL_SERVICE_NAME", "mcp-stateless-demo")
    return name.replace("ops-mcp-", "").replace("mcp-protocol-", "")


def _is_mcp(message: str, extras: dict[str, object]) -> bool:
    return (
        bool(extras.get("mcp_method"))
        or message.startswith("MCP")
        or str(extras.get("run_event", "")).startswith("mcp.")
    )


def _field_sort(item: tuple[str, object]) -> tuple[int, str]:
    key = item[0]
    return (_FIELD_ORDER.index(key) if key in _FIELD_ORDER else len(_FIELD_ORDER), key)


def _field_value(key: str, value: object) -> str:
    if isinstance(value, bool):
        # "session=no" is the whole point of the stateless path; "session=False" is not.
        return "yes" if value else "no"
    if key == "run_id":
        return str(value)[:8]
    if isinstance(value, float):
        return f"{value:.1f}"
    text = str(value)
    return f'"{text}"' if " " in text else text


class DemoIdGenerator(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        requested = _requested_trace_id.get()
        return requested if requested is not None else super().generate_trace_id()


class DemoFormatter(logging.Formatter):
    # color_message is uvicorn's ANSI-escaped copy of the message; it is noise here.
    _standard = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "color_message"}

    def extras(self, record: logging.LogRecord) -> dict[str, object]:
        return {
            key: value
            for key, value in record.__dict__.items()
            if key not in self._standard and not key.startswith("otel")
        }


class ConsoleFormatter(DemoFormatter):
    """One aligned line per event, readable from the back of the room.

    time  level  service  phase  message  key=value ...
    """

    def format(self, record: logging.LogRecord) -> str:
        extras = self.extras(record)
        phase = str(extras.get("run_phase", ""))
        message = record.getMessage()
        # The JSON-RPC verb gets its own column so the protocol sequence reads down the
        # page. The arrow points toward the MCP server on both sides of the wire.
        verb = str(extras.get("mcp_method", ""))
        arrow = _ARROWS.get(str(extras.get("mcp_direction", "")), " ")
        fields = " ".join(
            f"{_FIELD_NAMES.get(key, key)}={_field_value(key, value)}"
            for key, value in sorted(extras.items(), key=_field_sort)
            if key not in _HIDDEN_FIELDS and value is not None and value != ""
            and not (key == "mcp_method" and verb)
        )
        # Pad before painting: ANSI escapes would otherwise count toward the width.
        level = _LEVEL_NAMES.get(record.levelname, record.levelname)
        verb_column = (
            _paint(f"{arrow} {verb}".ljust(_VERB_WIDTH), _VERB) if verb else " " * _VERB_WIDTH
        )
        body = _paint(message.ljust(46) if fields else message, _MCP if _is_mcp(message, extras) else "")
        line = (
            f"{self.formatTime(record, '%H:%M:%S')} "
            f"{_paint(f'{level:<5}', _LEVEL_COLORS.get(record.levelname, ''))} "
            f"{_paint(f'{_service():<9}', _DIM)} "
            f"{_paint(f'{phase:<8}', _PHASE)} "
            f"{verb_column} "
            f"{body}"
        )
        if fields:
            line = f"{line}  {_paint(fields, _DIM)}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


class JsonFormatter(DemoFormatter):
    def format(self, record: logging.LogRecord) -> str:
        span_context = trace.get_current_span().get_span_context()
        payload: dict[str, object] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "severity": record.levelname,
            "logger": record.name,
            "service": os.environ.get("OTEL_SERVICE_NAME", "mcp-stateless-demo"),
            "message": record.getMessage(),
        }
        if span_context.is_valid:
            payload["trace_id"] = trace.format_trace_id(span_context.trace_id)
            payload["span_id"] = trace.format_span_id(span_context.span_id)
        payload.update(self.extras(record))
        return json.dumps(payload, sort_keys=True, default=str)


class QuietPathFilter(logging.Filter):
    """Demotes uvicorn access lines for probe, poll, and asset paths to DEBUG."""

    def __init__(self, prefixes: tuple[str, ...]):
        super().__init__()
        self.prefixes = prefixes

    def filter(self, record: logging.LogRecord) -> bool:
        path = _access_path(record)
        if path and path.startswith(self.prefixes):
            record.levelno = logging.DEBUG
            record.levelname = "DEBUG"
        return True


def _access_path(record: logging.LogRecord) -> str:
    # uvicorn.access passes (client_addr, method, path, http_version, status_code).
    if isinstance(record.args, tuple) and len(record.args) >= 3:
        return str(record.args[2])
    message = record.getMessage()
    start = message.find('"')
    if start == -1:
        return ""
    parts = message[start + 1 :].split(" ")
    return parts[1] if len(parts) >= 2 else ""


def configure_logging() -> int:
    """Routes every logger through one stdout handler at LOG_LEVEL (default INFO).

    Startup lines, incoming requests, and MCP calls stay at INFO. Probes, polls, and
    third-party success chatter drop to DEBUG, so `LOG_LEVEL=DEBUG` brings them back.
    Output is human-readable text; set `LOG_FORMAT=json` when something needs to parse it.
    """
    level = logging.getLevelNamesMapping().get(
        os.environ.get("LOG_LEVEL", "INFO").strip().upper(), logging.INFO
    )
    prefixes = tuple(
        item.strip()
        for item in os.environ.get("LOG_QUIET_PATHS", _QUIET_PATHS_DEFAULT).split(",")
        if item.strip()
    )

    text_output = os.environ.get("LOG_FORMAT", "text").strip().lower() != "json"
    stdout = logging.StreamHandler(sys.stdout)
    stdout.setFormatter(ConsoleFormatter() if text_output else JsonFormatter())
    stdout.setLevel(level)

    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    root.addHandler(stdout)

    # uvicorn installs its own handlers in Config.load() before importing the app, so
    # clearing them here wins and its output lands in the same JSON format as ours.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers.clear()
        logger.propagate = True
        logger.setLevel(logging.INFO)
    logging.getLogger("uvicorn.access").addFilter(QuietPathFilter(prefixes))

    # In DEBUG the libraries are allowed up to INFO; their own DEBUG output is verbose
    # enough to bury the request and MCP lines this configuration exists to surface.
    quiet_level = logging.INFO if level <= logging.DEBUG else logging.WARNING
    for name in _QUIET_LOGGERS:
        logging.getLogger(name).setLevel(quiet_level)

    return level


@dataclass(frozen=True)
class Telemetry:
    tracer: trace.Tracer
    meter: metrics.Meter
    logger: logging.Logger


def configure_telemetry(service_name: str) -> Telemetry:
    global _configured
    if _configured is not None:
        return _configured

    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.namespace": "mcp-stateless-demo",
            "deployment.environment.name": "local-kind",
            "demo.scenario": "mcp-protocol-evolution",
            "k8s.pod.name": os.environ.get("HOSTNAME", "local-process"),
            "k8s.pod.ip": os.environ.get("POD_IP", ""),
            "k8s.namespace.name": os.environ.get("POD_NAMESPACE", "mcp-stateless-demo"),
        }
    )
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    insecure = os.environ.get("OTEL_EXPORTER_OTLP_INSECURE", "true").lower() == "true"

    tracer_provider = TracerProvider(resource=resource, id_generator=DemoIdGenerator())
    if endpoint:
        tracer_provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=insecure))
        )
    trace.set_tracer_provider(tracer_provider)

    readers = []
    if endpoint:
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=endpoint, insecure=insecure),
                export_interval_millis=5000,
            )
        )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=readers))

    level = configure_logging()

    # Stdout is the root handler's job; this logger only adds the OTLP export leg so
    # that library logs stay local instead of being shipped to the Collector.
    logger = logging.getLogger(f"mcp_stateless_demo.{service_name}")
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = True
    if endpoint:
        logger_provider = LoggerProvider(resource=resource)
        logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint, insecure=insecure))
        )
        logger.addHandler(LoggingHandler(level=level, logger_provider=logger_provider))

    _configured = Telemetry(
        tracer=trace.get_tracer("mcp-stateless-demo", "0.1.0"),
        meter=metrics.get_meter("mcp-stateless-demo", "0.1.0"),
        logger=logger,
    )
    return _configured


@contextmanager
def requested_trace_id(trace_id: str) -> Iterator[None]:
    token = _requested_trace_id.set(int(trace_id, 16))
    try:
        yield
    finally:
        _requested_trace_id.reset(token)
