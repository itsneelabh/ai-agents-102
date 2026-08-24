from __future__ import annotations

import json
import os
from typing import Any, Awaitable, Callable

from opentelemetry import propagate
from opentelemetry.trace import SpanKind, Status, StatusCode

from .telemetry import Telemetry


ASGIApp = Callable[[dict[str, Any], Callable[..., Awaitable[dict[str, Any]]], Callable[..., Awaitable[None]]], Awaitable[None]]


class MCPBoundaryMiddleware:
    """Adds Pod attribution and an educational HTTP boundary span around MCP."""

    def __init__(
        self,
        app: ASGIApp,
        telemetry: Telemetry,
        *,
        deployment_name: str,
        protocol_path: str,
    ):
        self.app = app
        self.telemetry = telemetry
        self.deployment_name = deployment_name
        self.protocol_path = protocol_path
        self.pod_name = os.environ.get("HOSTNAME", "local-process")
        self.namespace = os.environ.get("POD_NAMESPACE", "mcp-stateless-demo")

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[..., Awaitable[dict[str, Any]]],
        send: Callable[..., Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http" or scope.get("path") != "/mcp":
            await self.app(scope, receive, send)
            return

        if scope.get("method") != "POST":
            await self._pass_stream(scope, receive, send)
            return

        received: list[dict[str, Any]] = []
        body = bytearray()
        while True:
            message = await receive()
            received.append(message)
            body.extend(message.get("body", b""))
            if not message.get("more_body", False):
                break

        payload = _json_object(bytes(body))
        method = str(payload.get("method") or "request")
        params = payload.get("params") if isinstance(payload.get("params"), dict) else {}
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        request_headers = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in scope.get("headers", [])
        }
        parent = propagate.extract(meta or request_headers)
        version = (
            request_headers.get("mcp-protocol-version")
            or meta.get("io.modelcontextprotocol/protocolVersion")
            or params.get("protocolVersion")
            or "pre-negotiation"
        )
        replay_index = 0

        async def replay_receive() -> dict[str, Any]:
            nonlocal replay_index
            if replay_index < len(received):
                message = received[replay_index]
                replay_index += 1
                return message
            return {"type": "http.request", "body": b"", "more_body": False}

        with self.telemetry.tracer.start_as_current_span(
            f"MCP HTTP {method}",
            context=parent,
            kind=SpanKind.SERVER,
            attributes={
                "http.request.method": scope.get("method", "POST"),
                "url.path": "/mcp",
                "rpc.system": "jsonrpc",
                "mcp.method.name": method,
                "mcp.protocol.version": str(version),
                "mcp.session.id.present": bool(request_headers.get("mcp-session-id")),
                "mcp.protocol.path": self.protocol_path,
                "k8s.namespace.name": self.namespace,
                "k8s.deployment.name": self.deployment_name,
                "k8s.pod.name": self.pod_name,
            },
        ) as span:
            self.telemetry.logger.info(
                "MCP request received" if "id" in payload else "MCP notification received",
                extra={
                    "mcp_method": method,
                    "mcp_direction": "recv",
                    "jsonrpc_id": payload.get("id"),
                    "mcp_protocol_version": str(version),
                    "mcp_session_id_present": bool(request_headers.get("mcp-session-id")),
                    "k8s_pod_name": self.pod_name,
                },
            )

            async def traced_send(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    response_headers = list(message.get("headers", []))
                    response_headers.extend(
                        [
                            (b"x-demo-serving-pod", self.pod_name.encode("latin1")),
                            (b"x-demo-deployment", self.deployment_name.encode("latin1")),
                            (b"x-demo-protocol-path", self.protocol_path.encode("latin1")),
                        ]
                    )
                    message = {**message, "headers": response_headers}
                    span.set_attribute("http.response.status_code", int(message.get("status", 0)))
                    self.telemetry.logger.info(
                        "MCP response sent",
                        extra={
                            "mcp_method": method,
                            "mcp_direction": "send",
                            "jsonrpc_id": payload.get("id"),
                            "http_status_code": int(message.get("status", 0)),
                            "mcp_session_id_issued": any(
                                key.lower() == b"mcp-session-id" for key, _ in response_headers
                            ),
                            "k8s_pod_name": self.pod_name,
                        },
                    )
                await send(message)

            try:
                await self.app(scope, replay_receive, traced_send)
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise

    async def _pass_stream(
        self,
        scope: dict[str, Any],
        receive: Callable[..., Awaitable[dict[str, Any]]],
        send: Callable[..., Awaitable[None]],
    ) -> None:
        request_headers = {
            key.decode("latin1").lower(): value.decode("latin1")
            for key, value in scope.get("headers", [])
        }
        with self.telemetry.tracer.start_as_current_span(
            "MCP HTTP stream",
            context=propagate.extract(request_headers),
            kind=SpanKind.SERVER,
            attributes={
                "http.request.method": scope.get("method", "GET"),
                "url.path": "/mcp",
                "mcp.method.name": "transport/stream",
                "mcp.protocol.version": request_headers.get("mcp-protocol-version", "pre-negotiation"),
                "mcp.session.id.present": bool(request_headers.get("mcp-session-id")),
                "mcp.protocol.path": self.protocol_path,
                "k8s.namespace.name": self.namespace,
                "k8s.deployment.name": self.deployment_name,
                "k8s.pod.name": self.pod_name,
            },
        ) as span:
            self.telemetry.logger.info(
                "MCP transport request received",
                extra={
                    "mcp_method": "transport/stream",
                    "mcp_direction": "recv",
                    "http_request_method": scope.get("method", "GET"),
                    "mcp_protocol_version": request_headers.get(
                        "mcp-protocol-version", "pre-negotiation"
                    ),
                    "mcp_session_id_present": bool(request_headers.get("mcp-session-id")),
                    "k8s_pod_name": self.pod_name,
                },
            )

            async def traced_send(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    response_headers = list(message.get("headers", []))
                    response_headers.extend(
                        [
                            (b"x-demo-serving-pod", self.pod_name.encode("latin1")),
                            (b"x-demo-deployment", self.deployment_name.encode("latin1")),
                            (b"x-demo-protocol-path", self.protocol_path.encode("latin1")),
                        ]
                    )
                    message = {**message, "headers": response_headers}
                    span.set_attribute("http.response.status_code", int(message.get("status", 0)))
                await send(message)

            await self.app(scope, receive, traced_send)


def _json_object(content: bytes) -> dict[str, Any]:
    try:
        value = json.loads(content or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}
    return value if isinstance(value, dict) else {}
