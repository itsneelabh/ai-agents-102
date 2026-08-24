from __future__ import annotations

import json
import os
from functools import wraps
from typing import Any, Awaitable, Callable, ParamSpec, TypeVar

from demo_common.asgi import MCPBoundaryMiddleware
from demo_common.mcp_output_models import GetPodStatusResult, ListWorkloadsResult
from demo_common.operations import NAMESPACE, get_pod_status as read_pod_status
from demo_common.operations import list_workloads as read_workloads
from demo_common.telemetry import configure_telemetry


telemetry = configure_telemetry("ops-mcp-legacy")

Parameters = ParamSpec("Parameters")
Result = TypeVar("Result")

from mcp.server.fastmcp import FastMCP  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from opentelemetry.trace import Status, StatusCode  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402


def _csv_env(name: str, fallback: list[str]) -> list[str]:
    value = os.environ.get(name, "").strip()
    return [item.strip() for item in value.split(",") if item.strip()] if value else fallback


def _arguments(kwargs: dict[str, Any]) -> str:
    return json.dumps(kwargs, sort_keys=True, default=str)


def _traced_tool(
    name: str,
) -> Callable[
    [Callable[Parameters, Awaitable[Result]]],
    Callable[Parameters, Awaitable[Result]],
]:
    """Add tracing without weakening the tool's input or output annotations."""

    def decorate(
        function: Callable[Parameters, Awaitable[Result]],
    ) -> Callable[Parameters, Awaitable[Result]]:
        @wraps(function)
        async def wrapped(*args: Parameters.args, **kwargs: Parameters.kwargs) -> Result:
            with telemetry.tracer.start_as_current_span(
                f"mcp.tool {name}",
                attributes={
                    "gen_ai.operation.name": "execute_tool",
                    "gen_ai.tool.name": name,
                    "mcp.tool.name": name,
                    "mcp.protocol.version": "2025-11-25",
                    "k8s.namespace.name": NAMESPACE,
                    "k8s.pod.name": os.environ.get("HOSTNAME", "local-process"),
                },
            ) as span:
                telemetry.logger.info(
                    "MCP tool started",
                    extra={"mcp_tool_name": name, "mcp_tool_arguments": _arguments(kwargs)},
                )
                try:
                    result = await function(*args, **kwargs)
                    telemetry.logger.info(
                        "MCP tool completed",
                        extra={"mcp_tool_name": name, "mcp_protocol_version": "2025-11-25"},
                    )
                    return result
                except Exception as exc:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR, str(exc)))
                    telemetry.logger.exception("MCP tool failed", extra={"mcp_tool_name": name})
                    raise

        return wrapped

    return decorate


mcp = FastMCP(
    "Kubernetes Operations - 2025 Handshake",
    instructions=(
        "Read-only Kubernetes tools for the MCP protocol evolution demonstration. "
        f"All operations are restricted to the {NAMESPACE} namespace."
    ),
    host="0.0.0.0",
    port=8080,
    streamable_http_path="/mcp",
    stateless_http=False,
    json_response=True,
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=_csv_env(
            "MCP_ALLOWED_HOSTS",
            [
                "ops-mcp-legacy:*",
                "ops-mcp-legacy.mcp-stateless-demo.svc.cluster.local:*",
                "mcp-legacy.localtest.me",
                "localhost:*",
                "127.0.0.1:*",
            ],
        ),
        allowed_origins=[],
    ),
)


@mcp.tool(structured_output=True)
@_traced_tool("list_workloads")
async def list_workloads() -> ListWorkloadsResult:
    """List Deployments and their ready, desired, and available replicas in mcp-stateless-demo."""

    # Validate the backend dictionary at the MCP boundary so tools/list and
    # structuredContent describe the same stable contract on both protocol paths.
    return ListWorkloadsResult.model_validate(await read_workloads(telemetry))


@mcp.tool(structured_output=True)
@_traced_tool("get_pod_status")
async def get_pod_status(label_selector: str = "") -> GetPodStatusResult:
    """Get Pod phase, container readiness, and restarts, optionally filtered by label selector."""

    # The legacy transport/session behavior differs, but the server-owned tool
    # contract stays identical to the stateless server's contract.
    return GetPodStatusResult.model_validate(
        await read_pod_status(telemetry, label_selector)
    )


@mcp.custom_route("/health/live", methods=["GET"])
async def health_live(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "protocol_path": "2025-handshake"})


@mcp.custom_route("/health/ready", methods=["GET"])
async def health_ready(_: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ready",
            "protocol_path": "2025-handshake",
            "stateful_session": True,
            "pod": os.environ.get("HOSTNAME", "local-process"),
        }
    )


app = MCPBoundaryMiddleware(
    mcp.streamable_http_app(),
    telemetry,
    deployment_name="ops-mcp-legacy",
    protocol_path="2025-handshake",
)
