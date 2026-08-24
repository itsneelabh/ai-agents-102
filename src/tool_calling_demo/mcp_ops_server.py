from __future__ import annotations

import json
import os
from functools import wraps
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from opentelemetry import propagate
from opentelemetry.trace import SpanKind, Status, StatusCode
from starlette.requests import Request
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import JSONResponse

from .live_telemetry import configure_telemetry


NAMESPACE = os.environ.get("MCP_OPS_NAMESPACE", "agent-demo")
KUBERNETES_URL = os.environ.get("KUBERNETES_SERVICE_URL", "https://kubernetes.default.svc").rstrip("/")
JAEGER_QUERY_URL = os.environ.get(
    "JAEGER_QUERY_URL", "http://jaeger.travel-demo.svc.cluster.local:16686"
).rstrip("/")
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")

telemetry = configure_telemetry("ops-mcp-server")
tool_counter = telemetry.meter.create_counter("mcp.server.tool.calls")


def _csv_env(name: str, fallback: list[str]) -> list[str]:
    value = os.environ.get(name, "").strip()
    return [item.strip() for item in value.split(",") if item.strip()] if value else fallback


def _traced_tool(name: str) -> Callable[[Callable[..., Awaitable[dict[str, Any]]]], Callable[..., Awaitable[dict[str, Any]]]]:
    def decorator(
        function: Callable[..., Awaitable[dict[str, Any]]],
    ) -> Callable[..., Awaitable[dict[str, Any]]]:
        @wraps(function)
        async def wrapped(*args: Any, **kwargs: Any) -> dict[str, Any]:
            with telemetry.tracer.start_as_current_span(
                f"mcp.tool {name}",
                attributes={
                    "mcp.tool.name": name,
                    "tool.type": "mcp",
                    "k8s.namespace.name": NAMESPACE,
                },
            ) as span:
                try:
                    return await function(*args, **kwargs)
                except Exception as exc:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR, str(exc)))
                    raise

        return wrapped

    return decorator


mcp = FastMCP(
    "Kubernetes Operations",
    instructions=(
        "Read-only tools for inspecting the agent-demo namespace and summarizing a known Jaeger trace. "
        "Tool output is bounded for an educational local-cluster demonstration."
    ),
    host="0.0.0.0",
    port=int(os.environ.get("PORT", "8080")),
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_csv_env(
            "MCP_ALLOWED_HOSTS",
            [
                "ops-mcp-server:*",
                "ops-mcp-server.agent-demo.svc.cluster.local:*",
                "ops-mcp.localtest.me",
                "localhost:*",
                "127.0.0.1:*",
            ],
        ),
        allowed_origins=_csv_env(
            "MCP_ALLOWED_ORIGINS",
            [
                "http://mcp-ops.localtest.me",
                "http://ops-mcp.localtest.me",
                "http://localhost:*",
                "http://127.0.0.1:*",
            ],
        ),
    ),
)


@mcp.tool(structured_output=True)
@_traced_tool("list_workloads")
async def list_workloads() -> dict[str, Any]:
    """List Deployments and their ready, desired, and available replica state in agent-demo."""
    body = await _kubernetes_get(f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments", "deployments")
    workloads = []
    for item in body.get("items", []):
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
        desired = int(spec.get("replicas") or 0)
        ready = int(status.get("readyReplicas") or 0)
        workloads.append(
            {
                "name": metadata.get("name", ""),
                "desired_replicas": desired,
                "ready_replicas": ready,
                "available_replicas": int(status.get("availableReplicas") or 0),
                "healthy": desired == ready,
                "images": [container.get("image", "") for container in containers],
            }
        )
    return _record_tool_result("list_workloads", {"namespace": NAMESPACE, "workloads": workloads})


@mcp.tool(structured_output=True)
@_traced_tool("get_pod_status")
async def get_pod_status(label_selector: str = "") -> dict[str, Any]:
    """Get Pod phase, container readiness, and restart counts in agent-demo, optionally filtered by label selector."""
    path = f"/api/v1/namespaces/{NAMESPACE}/pods"
    if label_selector:
        path = f"{path}?labelSelector={quote(label_selector, safe='=,')}"
    body = await _kubernetes_get(path, "pods")
    pods = []
    for item in body.get("items", []):
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        container_statuses = status.get("containerStatuses") or []
        containers = [
            {
                "name": container.get("name", ""),
                "ready": bool(container.get("ready")),
                "restart_count": int(container.get("restartCount") or 0),
                "image": container.get("image", ""),
            }
            for container in container_statuses
        ]
        pods.append(
            {
                "name": metadata.get("name", ""),
                "phase": status.get("phase", "Unknown"),
                "node": spec.get("nodeName", ""),
                "pod_ip": status.get("podIP", ""),
                "ready": bool(containers) and all(container["ready"] for container in containers),
                "total_restarts": sum(container["restart_count"] for container in containers),
                "containers": containers,
            }
        )
    return _record_tool_result(
        "get_pod_status",
        {"namespace": NAMESPACE, "label_selector": label_selector, "pods": pods},
    )


@mcp.tool(structured_output=True)
@_traced_tool("get_recent_logs")
async def get_recent_logs(pod_name: str, container: str = "", tail_lines: int = 20) -> dict[str, Any]:
    """Read a bounded recent log tail from one Pod in agent-demo. Use get_pod_status to find Pod names."""
    tail = max(1, min(int(tail_lines), 50))
    path = f"/api/v1/namespaces/{NAMESPACE}/pods/{quote(pod_name, safe='')}/log?tailLines={tail}"
    if container:
        path += f"&container={quote(container, safe='')}"
    text = await _kubernetes_get_text(path, "pods/log")
    lines = text.splitlines()[-tail:]
    return _record_tool_result(
        "get_recent_logs",
        {
            "namespace": NAMESPACE,
            "pod_name": pod_name,
            "container": container or None,
            "tail_lines": tail,
            "lines": lines,
        },
    )


@mcp.tool(structured_output=True)
@_traced_tool("get_trace_summary")
async def get_trace_summary(trace_id: str) -> dict[str, Any]:
    """Summarize services, span names, duration, and errors for one known Jaeger trace ID."""
    if len(trace_id) not in {16, 32} or any(character not in "0123456789abcdefABCDEF" for character in trace_id):
        raise ValueError("trace_id must be 16 or 32 hexadecimal characters")
    body = await _jaeger_get(f"/api/traces/{trace_id}")
    traces = body.get("data") or []
    if not traces:
        return _record_tool_result("get_trace_summary", {"trace_id": trace_id, "found": False})
    trace_data = traces[0]
    processes = trace_data.get("processes") or {}
    spans = trace_data.get("spans") or []
    services = sorted(
        {
            (processes.get(span.get("processID")) or {}).get("serviceName", "unknown")
            for span in spans
        }
    )
    error_spans = []
    for span in spans:
        tags = {tag.get("key"): tag.get("value") for tag in span.get("tags") or []}
        if tags.get("error") is True or tags.get("otel.status_code") == "ERROR":
            error_spans.append(span.get("operationName", ""))
    starts = [int(span.get("startTime") or 0) for span in spans]
    ends = [
        int(span.get("startTime") or 0) + int(span.get("duration") or 0)
        for span in spans
    ]
    return _record_tool_result(
        "get_trace_summary",
        {
            "trace_id": trace_id,
            "found": True,
            "services": services,
            "span_count": len(spans),
            "duration_ms": round((max(ends) - min(starts)) / 1000, 2) if spans else 0,
            "error_spans": error_spans,
            "span_names": sorted({span.get("operationName", "") for span in spans}),
        },
    )


@mcp.custom_route("/health/live", methods=["GET"])
async def health_live(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/health/ready", methods=["GET"])
async def health_ready(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ready", "namespace": NAMESPACE})


def _record_tool_result(name: str, result: dict[str, Any]) -> dict[str, Any]:
    tool_counter.add(1, {"mcp.tool.name": name})
    telemetry.logger.info(
        "MCP tool completed",
        extra={"mcp_tool_name": name, "result_bytes": len(json.dumps(result, default=str))},
    )
    return result


async def _kubernetes_get(path: str, resource: str) -> dict[str, Any]:
    text = await _downstream_get(
        f"{KUBERNETES_URL}{path}",
        resource,
        headers=_kubernetes_headers(),
        verify=_kubernetes_verify(),
    )
    return json.loads(text)


async def _kubernetes_get_text(path: str, resource: str) -> str:
    return await _downstream_get(
        f"{KUBERNETES_URL}{path}",
        resource,
        headers=_kubernetes_headers(),
        verify=_kubernetes_verify(),
    )


async def _jaeger_get(path: str) -> dict[str, Any]:
    text = await _downstream_get(f"{JAEGER_QUERY_URL}{path}", "jaeger_trace", headers={}, verify=True)
    return json.loads(text)


async def _downstream_get(
    url: str,
    resource: str,
    *,
    headers: dict[str, str],
    verify: bool | str,
) -> str:
    with telemetry.tracer.start_as_current_span(
        f"HTTP GET {resource}",
        kind=SpanKind.CLIENT,
        attributes={
            "http.request.method": "GET",
            "url.full": url.split("?")[0],
            "server.address": KUBERNETES_URL if resource != "jaeger_trace" else JAEGER_QUERY_URL,
            "k8s.namespace.name": NAMESPACE if resource != "jaeger_trace" else "",
            "k8s.resource.type": resource,
        },
    ) as span:
        request_headers = dict(headers)
        propagate.inject(request_headers)
        async with httpx.AsyncClient(timeout=10, verify=verify) as client:
            response = await client.get(url, headers=request_headers)
        span.set_attribute("http.response.status_code", response.status_code)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            raise
        return response.text


def _kubernetes_headers() -> dict[str, str]:
    token_path = SERVICE_ACCOUNT_DIR / "token"
    if not token_path.exists():
        raise RuntimeError("Kubernetes ServiceAccount token is unavailable")
    return {"authorization": f"Bearer {token_path.read_text(encoding='utf-8').strip()}"}


def _kubernetes_verify() -> str | bool:
    ca_path = SERVICE_ACCOUNT_DIR / "ca.crt"
    return str(ca_path) if ca_path.exists() else True


class MCPServerTracingMiddleware:
    def __init__(self, wrapped: Callable[..., Awaitable[None]]):
        self.wrapped = wrapped

    async def __call__(self, scope: dict[str, Any], receive: Callable[..., Any], send: Callable[..., Any]) -> None:
        if scope.get("type") != "http" or scope.get("path") != "/mcp":
            await self.wrapped(scope, receive, send)
            return

        messages: list[dict[str, Any]] = []
        body = bytearray()
        more_body = True
        while more_body:
            message = await receive()
            messages.append(message)
            body.extend(message.get("body", b""))
            more_body = bool(message.get("more_body", False))

        request_body: dict[str, Any] = {}
        try:
            request_body = json.loads(body or b"{}")
        except json.JSONDecodeError:
            pass
        method = str(request_body.get("method") or "request")
        headers = {key.decode("latin1"): value.decode("latin1") for key, value in scope.get("headers", [])}
        parent_context = propagate.extract(headers)
        replay_index = 0

        async def replay_receive() -> dict[str, Any]:
            nonlocal replay_index
            if replay_index < len(messages):
                value = messages[replay_index]
                replay_index += 1
                return value
            return {"type": "http.request", "body": b"", "more_body": False}

        with telemetry.tracer.start_as_current_span(
            f"MCP {method}",
            context=parent_context,
            kind=SpanKind.SERVER,
            attributes={
                "http.request.method": scope.get("method", "POST"),
                "url.path": scope.get("path", "/mcp"),
                "mcp.method": method,
                "mcp.transport": "streamable_http",
                "rpc.system": "jsonrpc",
            },
        ) as span:
            async def traced_send(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    span.set_attribute("http.response.status_code", int(message.get("status", 0)))
                await send(message)

            try:
                await self.wrapped(scope, replay_receive, traced_send)
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise


cors_app = CORSMiddleware(
    mcp.streamable_http_app(),
    allow_origin_regex=(
        r"^http://(localhost|127\.0\.0\.1)(:\d+)?$|"
        r"^http://(mcp-ops|ops-mcp)\.localtest\.me$"
    ),
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Mcp-Session-Id"],
)
app = MCPServerTracingMiddleware(cors_app)
