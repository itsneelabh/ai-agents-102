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


telemetry = configure_telemetry("ops-mcp-stateless")

Parameters = ParamSpec("Parameters")
Result = TypeVar("Result")

from mcp.server import MCPServer  # noqa: E402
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
                    "mcp.protocol.version": "2026-07-28",
                    "mcp.session.id.present": False,
                    "k8s.namespace.name": NAMESPACE,
                    "k8s.deployment.name": "ops-mcp-stateless",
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
                        extra={"mcp_tool_name": name, "mcp_protocol_version": "2026-07-28"},
                    )
                    return result
                except Exception as exc:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR, str(exc)))
                    telemetry.logger.exception("MCP tool failed", extra={"mcp_tool_name": name})
                    raise

        return wrapped

    return decorate


mcp = MCPServer(
    "Kubernetes Operations - 2026 Stateless",
    description="Handshake-free, sessionless MCP operations server for a Kubernetes scale-out demonstration.",
    instructions=(
        "Read-only Kubernetes tools for the MCP protocol evolution demonstration. "
        f"All operations are restricted to the {NAMESPACE} namespace."
    ),
    version="0.1.0",
)


@mcp.tool(structured_output=True)
@_traced_tool("list_workloads")
async def list_workloads() -> ListWorkloadsResult:
    """List Deployments and their ready, desired, and available replicas in mcp-stateless-demo."""

    # The backend adapter remains independent of MCP. Validate its dictionary at
    # this boundary so the returned structuredContent matches the advertised schema.
    return ListWorkloadsResult.model_validate(await read_workloads(telemetry))


@mcp.tool(structured_output=True)
@_traced_tool("get_pod_status")
async def get_pod_status(label_selector: str = "") -> GetPodStatusResult:
    """Get Pod phase, container readiness, and restarts, optionally filtered by label selector."""

    # The SDK serializes this validated model into structuredContent and also emits
    # the compatible text representation expected by older MCP clients.
    return GetPodStatusResult.model_validate(
        await read_pod_status(telemetry, label_selector)
    )


@mcp.custom_route("/health/live", methods=["GET"])
async def health_live(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "protocol_path": "2026-stateless"})


@mcp.custom_route("/health/ready", methods=["GET"])
async def health_ready(_: Request) -> JSONResponse:
    return JSONResponse(
        {
            "status": "ready",
            "protocol_path": "2026-stateless",
            "sessionless_by_protocol": True,
            "pod": os.environ.get("HOSTNAME", "local-process"),
        }
    )


security = TransportSecuritySettings(
    allowed_hosts=_csv_env(
        "MCP_ALLOWED_HOSTS",
        [
            "ops-mcp-stateless:*",
            "ops-mcp-stateless.mcp-stateless-demo.svc.cluster.local:*",
            "mcp-stateless.localtest.me",
            "localhost:*",
            "127.0.0.1:*",
        ],
    ),
    allowed_origins=[],
)

# stateless_http deliberately remains false: the 2026 route is sessionless by protocol,
# and the SDK documents this switch as affecting only the legacy compatibility path.
app = MCPBoundaryMiddleware(
    mcp.streamable_http_app(
        json_response=True,
        stateless_http=False,
        transport_security=security,
        host="0.0.0.0",
    ),
    telemetry,
    deployment_name="ops-mcp-stateless",
    protocol_path="2026-stateless",
)
