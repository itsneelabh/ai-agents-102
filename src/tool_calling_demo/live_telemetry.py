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
    "requested_trace_id", default=None
)
_configured: "LiveTelemetry | None" = None


class DemoIdGenerator(RandomIdGenerator):
    def generate_trace_id(self) -> int:
        requested = _requested_trace_id.get()
        return requested if requested is not None else super().generate_trace_id()


class JsonFormatter(logging.Formatter):
    _standard = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}

    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span().get_span_context()
        payload: dict[str, object] = {
            "timestamp": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "severity": record.levelname,
            "service": os.environ.get("OTEL_SERVICE_NAME", "tool-calling-demo"),
            "message": record.getMessage(),
        }
        if span.is_valid:
            payload["trace_id"] = trace.format_trace_id(span.trace_id)
            payload["span_id"] = trace.format_span_id(span.span_id)
        for key, value in record.__dict__.items():
            if key not in self._standard and not key.startswith("otel"):
                payload[key] = value
        return json.dumps(payload, sort_keys=True, default=str)


@dataclass(frozen=True)
class LiveTelemetry:
    tracer: trace.Tracer
    meter: metrics.Meter
    logger: logging.Logger


def configure_telemetry(service_name: str) -> LiveTelemetry:
    global _configured
    if _configured is not None:
        return _configured

    os.environ.setdefault("OTEL_SERVICE_NAME", service_name)
    resource = Resource.create(
        {
            "service.name": service_name,
            "service.namespace": os.environ.get("SERVICE_NAMESPACE", "agent-demo"),
            "deployment.environment.name": os.environ.get("DEPLOYMENT_ENVIRONMENT", "local"),
            "demo.scenario": os.environ.get("DEMO_SCENARIO", "tool-calling-basics"),
            "k8s.pod.name": os.environ.get("HOSTNAME", "local-process"),
            "k8s.pod.ip": os.environ.get("POD_IP", ""),
            "k8s.namespace.name": os.environ.get("POD_NAMESPACE", "agent-demo"),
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
    meter_provider = MeterProvider(resource=resource, metric_readers=readers)
    metrics.set_meter_provider(meter_provider)

    logger = logging.getLogger("tool_calling_demo.live")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.propagate = False
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(JsonFormatter())
    logger.addHandler(stdout_handler)

    if endpoint:
        logger_provider = LoggerProvider(resource=resource)
        logger_provider.add_log_record_processor(
            BatchLogRecordProcessor(OTLPLogExporter(endpoint=endpoint, insecure=insecure))
        )
        logger.addHandler(LoggingHandler(level=logging.INFO, logger_provider=logger_provider))

    _configured = LiveTelemetry(
        tracer=trace.get_tracer("tool-calling-demo.live", "0.2.0"),
        meter=metrics.get_meter("tool-calling-demo.live", "0.2.0"),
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
