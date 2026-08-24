from __future__ import annotations

import contextvars
import html
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


SPAN_KIND_INTERNAL = "SPAN_KIND_INTERNAL"
SPAN_KIND_SERVER = "SPAN_KIND_SERVER"
SPAN_KIND_CLIENT = "SPAN_KIND_CLIENT"

_current_context: contextvars.ContextVar["TraceContext | None"] = contextvars.ContextVar(
    "current_trace_context", default=None
)


@dataclass(frozen=True)
class TraceContext:
    trace_id: str
    span_id: str
    trace_flags: str = "01"


def now_nanos() -> int:
    return time.time_ns()


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def format_traceparent(context: TraceContext) -> str:
    return f"00-{context.trace_id}-{context.span_id}-{context.trace_flags}"


def parse_traceparent(value: str | None) -> TraceContext | None:
    if not value:
        return None
    parts = value.strip().split("-")
    if len(parts) != 4:
        return None
    version, trace_id, span_id, flags = parts
    if version != "00" or len(trace_id) != 32 or len(span_id) != 16 or len(flags) != 2:
        return None
    try:
        int(trace_id, 16)
        int(span_id, 16)
        int(flags, 16)
    except ValueError:
        return None
    if trace_id == "0" * 32 or span_id == "0" * 16:
        return None
    return TraceContext(trace_id=trace_id, span_id=span_id, trace_flags=flags)


def current_context() -> TraceContext | None:
    return _current_context.get()


class TelemetrySink:
    def __init__(self, out_dir: str | Path):
        self.out_dir = Path(out_dir)
        self.raw_path = self.out_dir / "raw-events.ndjson"
        self._lock = threading.Lock()

    def reset(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.raw_path.write_text("", encoding="utf-8")

    def write(self, record: dict[str, Any]) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, sort_keys=True, separators=(",", ":"))
        with self._lock:
            with self.raw_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.write("\n")

    def read_records(self) -> list[dict[str, Any]]:
        if not self.raw_path.exists():
            return []
        records: list[dict[str, Any]] = []
        for line in self.raw_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
        return records


class Tracer:
    def __init__(self, service_name: str, sink: TelemetrySink, scope_name: str = "tool-calling-demo"):
        self.service_name = service_name
        self.sink = sink
        self.scope_name = scope_name

    def start_span(
        self,
        name: str,
        *,
        kind: str = SPAN_KIND_INTERNAL,
        parent: TraceContext | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> "Span":
        parent_context = parent if parent is not None else current_context()
        trace_id = parent_context.trace_id if parent_context else new_trace_id()
        parent_span_id = parent_context.span_id if parent_context else None
        span_context = TraceContext(trace_id=trace_id, span_id=new_span_id())
        return Span(
            tracer=self,
            name=name,
            kind=kind,
            context=span_context,
            parent_span_id=parent_span_id,
            attributes=attributes or {},
        )

    def emit_log(
        self,
        body: str,
        *,
        severity_text: str = "INFO",
        attributes: dict[str, Any] | None = None,
        context: TraceContext | None = None,
    ) -> None:
        trace_context = context if context is not None else current_context()
        self.sink.write(
            {
                "type": "log",
                "time_unix_nano": now_nanos(),
                "observed_time_unix_nano": now_nanos(),
                "service.name": self.service_name,
                "scope.name": self.scope_name,
                "severity_text": severity_text,
                "body": body,
                "trace_id": trace_context.trace_id if trace_context else "",
                "span_id": trace_context.span_id if trace_context else "",
                "attributes": attributes or {},
            }
        )

    def record_metric(
        self,
        name: str,
        value: int | float,
        *,
        unit: str = "1",
        attributes: dict[str, Any] | None = None,
        context: TraceContext | None = None,
    ) -> None:
        trace_context = context if context is not None else current_context()
        self.sink.write(
            {
                "type": "metric",
                "time_unix_nano": now_nanos(),
                "service.name": self.service_name,
                "scope.name": self.scope_name,
                "name": name,
                "value": value,
                "unit": unit,
                "trace_id": trace_context.trace_id if trace_context else "",
                "span_id": trace_context.span_id if trace_context else "",
                "attributes": attributes or {},
            }
        )


class Span:
    def __init__(
        self,
        *,
        tracer: Tracer,
        name: str,
        kind: str,
        context: TraceContext,
        parent_span_id: str | None,
        attributes: dict[str, Any],
    ):
        self.tracer = tracer
        self.name = name
        self.kind = kind
        self.context = context
        self.parent_span_id = parent_span_id
        self.attributes = dict(attributes)
        self.events: list[dict[str, Any]] = []
        self.start_time_unix_nano = 0
        self.end_time_unix_nano = 0
        self.status_code = "STATUS_CODE_OK"
        self.status_message = ""
        self._token: contextvars.Token[TraceContext | None] | None = None

    def __enter__(self) -> "Span":
        self.start_time_unix_nano = now_nanos()
        self._token = _current_context.set(self.context)
        return self

    def __exit__(self, exc_type: Any, exc: BaseException | None, traceback: Any) -> bool:
        if exc is not None:
            self.status_code = "STATUS_CODE_ERROR"
            self.status_message = str(exc)
            self.record_exception(exc)
        self.end_time_unix_nano = now_nanos()
        if self._token is not None:
            _current_context.reset(self._token)
        self.tracer.sink.write(
            {
                "type": "span",
                "trace_id": self.context.trace_id,
                "span_id": self.context.span_id,
                "parent_span_id": self.parent_span_id or "",
                "name": self.name,
                "kind": self.kind,
                "start_time_unix_nano": self.start_time_unix_nano,
                "end_time_unix_nano": self.end_time_unix_nano,
                "service.name": self.tracer.service_name,
                "scope.name": self.tracer.scope_name,
                "attributes": self.attributes,
                "events": self.events,
                "status": {"code": self.status_code, "message": self.status_message},
            }
        )
        return False

    def set_attribute(self, key: str, value: Any) -> None:
        self.attributes[key] = value

    def add_event(self, name: str, attributes: dict[str, Any] | None = None) -> None:
        self.events.append(
            {
                "time_unix_nano": now_nanos(),
                "name": name,
                "attributes": attributes or {},
            }
        )

    def record_exception(self, exc: BaseException) -> None:
        self.add_event(
            "exception",
            {
                "exception.type": exc.__class__.__name__,
                "exception.message": str(exc),
            },
        )


def export_all(sink: TelemetrySink) -> dict[str, Path]:
    records = sink.read_records()
    traces = to_otlp_traces(records)
    logs = to_otlp_logs(records)
    metrics = to_otlp_metrics(records)

    trace_path = sink.out_dir / "traces.otlp.json"
    log_path = sink.out_dir / "logs.otlp.json"
    metric_path = sink.out_dir / "metrics.otlp.json"
    viewer_path = sink.out_dir / "trace-viewer.html"

    write_json(trace_path, traces)
    write_json(log_path, logs)
    write_json(metric_path, metrics)
    write_trace_viewer(viewer_path, records)
    otlp_status_path = export_traces_to_otlp_http_if_configured(sink.out_dir, traces)

    paths = {
        "raw": sink.raw_path,
        "traces": trace_path,
        "logs": log_path,
        "metrics": metric_path,
        "viewer": viewer_path,
    }
    if otlp_status_path is not None:
        paths["otlp_export"] = otlp_status_path
    return paths


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def export_traces_to_otlp_http_if_configured(out_dir: Path, traces: dict[str, Any]) -> Path | None:
    endpoint = otlp_traces_endpoint_from_env()
    if not endpoint:
        return None
    status_path = out_dir / "otlp-export.json"
    started = now_nanos()
    try:
        response_status, response_body = post_otlp_json(endpoint, traces)
        payload = {
            "ok": 200 <= response_status < 300,
            "endpoint": endpoint,
            "http_status": response_status,
            "response_body": response_body,
            "started_unix_nano": started,
            "finished_unix_nano": now_nanos(),
        }
    except Exception as exc:
        payload = {
            "ok": False,
            "endpoint": endpoint,
            "error_type": exc.__class__.__name__,
            "error": str(exc),
            "started_unix_nano": started,
            "finished_unix_nano": now_nanos(),
        }
    write_json(status_path, payload)
    return status_path


def otlp_traces_endpoint_from_env() -> str | None:
    traces_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if traces_endpoint:
        return traces_endpoint
    base_endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip()
    if not base_endpoint:
        return None
    if base_endpoint.endswith("/v1/traces"):
        return base_endpoint
    return f"{base_endpoint.rstrip('/')}/v1/traces"


def post_otlp_json(endpoint: str, traces: dict[str, Any]) -> tuple[int, str]:
    body = json.dumps(traces, separators=(",", ":")).encode("utf-8")
    headers = {
        "content-type": "application/json",
        "user-agent": "tool-calling-demo/0.1.0",
    }
    extra_headers = parse_otlp_headers(os.environ.get("OTEL_EXPORTER_OTLP_HEADERS", ""))
    headers.update(extra_headers)
    request = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=float(os.environ.get("OTEL_EXPORTER_OTLP_TIMEOUT", "10"))) as response:
            return response.status, response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", errors="replace")


def parse_otlp_headers(value: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for part in value.split(","):
        if not part.strip() or "=" not in part:
            continue
        key, header_value = part.split("=", 1)
        headers[key.strip()] = header_value.strip()
    return headers


def resource_attributes_from_env() -> list[dict[str, Any]]:
    attributes: dict[str, Any] = {}
    if os.environ.get("HOSTNAME"):
        attributes["service.instance.id"] = os.environ["HOSTNAME"]
        attributes["k8s.pod.name"] = os.environ["HOSTNAME"]
    if os.environ.get("POD_NAMESPACE"):
        attributes["k8s.namespace.name"] = os.environ["POD_NAMESPACE"]
    if os.environ.get("DEPLOYMENT_ENVIRONMENT"):
        attributes["deployment.environment.name"] = os.environ["DEPLOYMENT_ENVIRONMENT"]
    for part in os.environ.get("OTEL_RESOURCE_ATTRIBUTES", "").split(","):
        if not part.strip() or "=" not in part:
            continue
        key, value = part.split("=", 1)
        attributes[key.strip()] = value.strip()
    return [_kv(key, value) for key, value in sorted(attributes.items())]


def to_otlp_traces(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    spans = [record for record in records if record.get("type") == "span"]
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for span in spans:
        grouped[(span["service.name"], span["scope.name"])].append(span)

    resource_spans = []
    for (service_name, scope_name), service_spans in sorted(grouped.items()):
        resource_spans.append(
            {
                "resource": {
                    "attributes": [
                        _kv("service.name", service_name),
                        _kv("telemetry.sdk.language", "python"),
                        _kv("telemetry.sdk.name", "demo-native"),
                        _kv("process.runtime.name", "cpython"),
                        *resource_attributes_from_env(),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": scope_name},
                        "spans": [_to_otlp_span(span) for span in sorted(service_spans, key=lambda s: s["start_time_unix_nano"])],
                    }
                ],
            }
        )
    return {"resourceSpans": resource_spans}


def to_otlp_logs(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    logs = [record for record in records if record.get("type") == "log"]
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for log in logs:
        grouped[(log["service.name"], log["scope.name"])].append(log)

    resource_logs = []
    for (service_name, scope_name), service_logs in sorted(grouped.items()):
        resource_logs.append(
            {
                "resource": {"attributes": [_kv("service.name", service_name)]},
                "scopeLogs": [
                    {
                        "scope": {"name": scope_name},
                        "logRecords": [_to_otlp_log(log) for log in sorted(service_logs, key=lambda l: l["time_unix_nano"])],
                    }
                ],
            }
        )
    return {"resourceLogs": resource_logs}


def to_otlp_metrics(records: Iterable[dict[str, Any]]) -> dict[str, Any]:
    metrics = [record for record in records if record.get("type") == "metric"]
    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for metric in metrics:
        grouped[(metric["service.name"], metric["scope.name"], metric["name"], metric["unit"])].append(metric)

    by_resource: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for (service_name, scope_name, name, unit), points in sorted(grouped.items()):
        by_resource[(service_name, scope_name)].append(
            {
                "name": name,
                "unit": unit,
                "gauge": {
                    "dataPoints": [
                        {
                            "timeUnixNano": str(point["time_unix_nano"]),
                            "asDouble": float(point["value"]),
                            "attributes": [
                                _kv("trace.id", point.get("trace_id", "")),
                                _kv("span.id", point.get("span_id", "")),
                                *[_kv(key, value) for key, value in sorted(point.get("attributes", {}).items())],
                            ],
                        }
                        for point in sorted(points, key=lambda p: p["time_unix_nano"])
                    ]
                },
            }
        )

    resource_metrics = []
    for (service_name, scope_name), service_metrics in sorted(by_resource.items()):
        resource_metrics.append(
            {
                "resource": {"attributes": [_kv("service.name", service_name)]},
                "scopeMetrics": [{"scope": {"name": scope_name}, "metrics": service_metrics}],
            }
        )
    return {"resourceMetrics": resource_metrics}


def _to_otlp_span(span: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "traceId": span["trace_id"],
        "spanId": span["span_id"],
        "name": span["name"],
        "kind": span["kind"],
        "startTimeUnixNano": str(span["start_time_unix_nano"]),
        "endTimeUnixNano": str(span["end_time_unix_nano"]),
        "attributes": [_kv(key, value) for key, value in sorted(span.get("attributes", {}).items())],
        "events": [
            {
                "timeUnixNano": str(event["time_unix_nano"]),
                "name": event["name"],
                "attributes": [_kv(key, value) for key, value in sorted(event.get("attributes", {}).items())],
            }
            for event in span.get("events", [])
        ],
        "status": span.get("status", {"code": "STATUS_CODE_OK"}),
    }
    if span.get("parent_span_id"):
        payload["parentSpanId"] = span["parent_span_id"]
    return payload


def _to_otlp_log(log: dict[str, Any]) -> dict[str, Any]:
    return {
        "timeUnixNano": str(log["time_unix_nano"]),
        "observedTimeUnixNano": str(log["observed_time_unix_nano"]),
        "severityText": log["severity_text"],
        "body": _any_value(log["body"]),
        "traceId": log.get("trace_id", ""),
        "spanId": log.get("span_id", ""),
        "attributes": [_kv(key, value) for key, value in sorted(log.get("attributes", {}).items())],
    }


def _kv(key: str, value: Any) -> dict[str, Any]:
    return {"key": key, "value": _any_value(value)}


def _any_value(value: Any) -> dict[str, Any]:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int) and not isinstance(value, bool):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, (list, tuple)):
        return {"arrayValue": {"values": [_any_value(item) for item in value]}}
    if isinstance(value, dict):
        return {"kvlistValue": {"values": [_kv(str(key), item) for key, item in sorted(value.items())]}}
    if value is None:
        return {"stringValue": ""}
    return {"stringValue": str(value)}


def write_trace_viewer(path: Path, records: list[dict[str, Any]]) -> None:
    spans = sorted(
        [record for record in records if record.get("type") == "span"],
        key=lambda span: (span["trace_id"], span["start_time_unix_nano"]),
    )
    if not spans:
        path.write_text("<!doctype html><title>No spans</title><p>No spans recorded.</p>", encoding="utf-8")
        return

    first_start = min(span["start_time_unix_nano"] for span in spans)
    last_end = max(span["end_time_unix_nano"] for span in spans)
    total = max(last_end - first_start, 1)
    by_id = {span["span_id"]: span for span in spans}
    depths = {span["span_id"]: _span_depth(span, by_id) for span in spans}

    rows = []
    for span in spans:
        offset_pct = ((span["start_time_unix_nano"] - first_start) / total) * 100
        width_pct = max(((span["end_time_unix_nano"] - span["start_time_unix_nano"]) / total) * 100, 0.4)
        duration_ms = (span["end_time_unix_nano"] - span["start_time_unix_nano"]) / 1_000_000
        attrs = span.get("attributes", {})
        service = span["service.name"]
        kind = span["kind"].replace("SPAN_KIND_", "").lower()
        color = _service_color(service)
        rows.append(
            f"""
            <tr>
              <td class="name" style="padding-left:{8 + depths[span['span_id']] * 18}px">
                <span class="pill" style="border-color:{color};color:{color}">{html.escape(service)}</span>
                <b>{html.escape(span['name'])}</b>
                <small>{html.escape(kind)} · {duration_ms:.2f} ms</small>
              </td>
              <td class="timeline">
                <div class="bar" style="left:{offset_pct:.3f}%;width:{width_pct:.3f}%;background:{color}"></div>
              </td>
              <td><code>{html.escape(attrs.get('tool.type', attrs.get('react.phase', attrs.get('gen_ai.operation.name', ''))))}</code></td>
              <td><code>{html.escape(span['span_id'])}</code></td>
            </tr>
            """
        )

    trace_ids = sorted({span["trace_id"] for span in spans})
    body = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Agent Tool Calling Trace</title>
  <style>
    :root {{ color-scheme: dark; --bg:#0d1117; --panel:#161b22; --ink:#e6edf3; --muted:#8b949e; --line:#30363d; }}
    body {{ margin:0; font:14px/1.45 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif; background:var(--bg); color:var(--ink); }}
    header {{ padding:28px 32px 18px; border-bottom:1px solid var(--line); }}
    h1 {{ margin:0 0 8px; font-size:24px; }}
    p {{ margin:0; color:var(--muted); }}
    main {{ padding:24px 32px 40px; }}
    table {{ width:100%; border-collapse:collapse; table-layout:fixed; background:var(--panel); border:1px solid var(--line); }}
    th,td {{ padding:10px 12px; border-bottom:1px solid var(--line); vertical-align:middle; }}
    th {{ text-align:left; color:#c9d1d9; font-weight:600; }}
    td.name {{ width:42%; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
    td.name b {{ display:block; margin-top:4px; overflow:hidden; text-overflow:ellipsis; }}
    td.name small {{ color:var(--muted); }}
    td.timeline {{ position:relative; width:38%; height:34px; background:linear-gradient(90deg, transparent 0, transparent 19%, rgba(255,255,255,.05) 20%, transparent 21%, transparent 39%, rgba(255,255,255,.05) 40%, transparent 41%, transparent 59%, rgba(255,255,255,.05) 60%, transparent 61%, transparent 79%, rgba(255,255,255,.05) 80%, transparent 81%); }}
    .bar {{ position:absolute; top:12px; height:10px; border-radius:999px; min-width:3px; }}
    .pill {{ display:inline-block; padding:1px 7px; border:1px solid; border-radius:999px; font-size:11px; }}
    code {{ color:#a5d6ff; }}
    .legend {{ margin:0 0 16px; color:var(--muted); }}
  </style>
</head>
<body>
  <header>
    <h1>Agent Tool Calling Trace</h1>
    <p>Trace IDs: <code>{html.escape(', '.join(trace_ids))}</code></p>
  </header>
  <main>
    <p class="legend">Read top to bottom: LLM reason call, tool dispatch, observe state update, decide/loop.</p>
    <table>
      <thead><tr><th>Span</th><th>Timeline</th><th>Phase</th><th>Span ID</th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </main>
</body>
</html>"""
    path.write_text(body, encoding="utf-8")


def _span_depth(span: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> int:
    depth = 0
    parent_id = span.get("parent_span_id")
    visited = set()
    while parent_id and parent_id in by_id and parent_id not in visited:
        visited.add(parent_id)
        depth += 1
        parent_id = by_id[parent_id].get("parent_span_id")
    return min(depth, 8)


def _service_color(service_name: str) -> str:
    colors = {
        "react-agent": "#58a6ff",
        "mock-llm-provider": "#a371f7",
        "shipping-api": "#3fb950",
        "policy-mcp-server": "#f0883e",
    }
    return colors.get(service_name, "#8b949e")


def env_out_dir(default: str = "telemetry/latest") -> Path:
    return Path(os.environ.get("TOOL_DEMO_TELEMETRY_OUT", default))
