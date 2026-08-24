"""Runtime behind the MCP presentation's full agent-interaction diagram.

The main path deliberately follows the same vocabulary used in ``mcp-problem.html``:

* connect/bootstrap: create an MCP client and establish the protocol path;
* discover/register: obtain server-owned tool metadata with ``tools/list``;
* reason: give the effective catalog to the model and receive a proposal;
* act: validate and route the proposal through MCP ``tools/call``;
* observe/decide: return the result to the model or finish the ReAct loop.

The separation is the architectural point of the demo. MCP supplies a reusable
client/server contract for discovery and invocation. The harness still owns the
conversation, model API, effective catalog, policy, validation, loop and telemetry.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable, Literal

import httpx2
from demo_common.telemetry import Telemetry, requested_trace_id
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import CallToolResult, Implementation, Tool
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from .llm import LLMResult, ToolCall, normalize_ollama_messages, parse_ollama_response


DEFAULT_QUESTION = (
    "Inspect the namespace and verify the stateless MCP server deployment specifically. "
    "Check Pod health and restarts only for the ops-mcp-stateless application; "
    "ignore the legacy server and agent."
)
TERMINAL_STATES = {"completed", "failed", "cancelled"}
# Matches the label the server middleware puts on the SSE/DELETE transport leg.
TRANSPORT_METHOD = "transport/stream"

# Scalar detail keys worth carrying into the log line. Everything else an event holds
# (full request bodies, tool schemas, SDK dumps, the final answer) belongs in the SSE
# stream and the trace, not in stdout.
LOGGED_EVENT_FIELDS = frozenset(
    {
        "decision",
        "duration_ms",
        "endpoint",
        "error",
        "finish_reason",
        "is_error",
        "iterations",
        "mcp_method",
        "mode",
        "negotiated_version",
        "observation_count",
        # "protocol" is deliberately absent: _append already stamps protocol_path, and
        # both render as protocol= on the console.
        "provider",
        "queue_depth",
        "reason",
        "serving_pod",
        "session_id_present",
        "source",
        "tool",
        "tool_calls",
    }
)
# These are the two configured comparison routes in this demo, not a limitation
# imposed by MCP. A new server connection still needs endpoint/auth/routing config;
# newly advertised tools on an existing route need no per-tool harness adapter.
Protocol = Literal["legacy", "stateless"]
Mode = Literal["mock", "ollama"]
# All architectural steps publish through one callback so the UI, logs and trace
# describe the same run without being coupled to the protocol implementation.
Emit = Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]]


@dataclass(frozen=True)
class RunEvent:
    """One presentation-friendly event emitted while an agent run progresses."""

    id: int
    type: str
    phase: str
    title: str
    timestamp: float
    details: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON shape streamed to the browser's event cards."""

        return {
            "id": self.id,
            "type": self.type,
            "phase": self.phase,
            "title": self.title,
            "timestamp": self.timestamp,
            "details": self.details,
        }


@dataclass
class RunRecord:
    """Harness-owned conversation state for one queued demonstration run.

    This state is deliberately outside MCP: the protocol transports capability
    operations, while the agent application owns its question, loop and answer.
    """

    run_id: str
    trace_id: str
    question: str
    mode: Mode
    protocol: Protocol
    status: str = "queued"
    answer: str | None = None
    error: str | None = None
    iterations: int = 0
    tool_calls: int = 0
    serving_pods: list[str] = field(default_factory=list)
    negotiated_version: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    events: list[RunEvent] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)

    def as_dict(self, jaeger_base_url: str) -> dict[str, Any]:
        """Build the run-status response, including its end-to-end trace link."""

        return {
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "question": self.question,
            "mode": self.mode,
            "protocol": self.protocol,
            "status": self.status,
            "answer": self.answer,
            "error": self.error,
            "iterations": self.iterations,
            "tool_calls": self.tool_calls,
            "serving_pods": self.serving_pods,
            "negotiated_version": self.negotiated_version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "trace_url": f"{jaeger_base_url.rstrip('/')}/trace/{self.trace_id}",
        }


@dataclass(frozen=True)
class DiscoveredTool:
    """Harness-side view of one server-owned entry returned by MCP ``tools/list``.

    Keeping this representation generic is what lets the harness accept new MCP
    tools without adding a Python class or validation function for every tool.
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None

    @classmethod
    def from_sdk(cls, tool: Tool) -> "DiscoveredTool":
        # The MCP SDK has already decoded the wire-level inputSchema/outputSchema
        # fields into the snake_case attributes copied below.
        return cls(
            name=tool.name,
            description=tool.description or "",
            input_schema=tool.input_schema,
            output_schema=tool.output_schema,
        )

    def llm_schema(self) -> dict[str, Any]:
        """Adapt MCP tool metadata to the function-tool shape Ollama expects."""

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                # The model uses the MCP input schema to construct tool arguments.
                "parameters": self.input_schema,
            },
        }

    def public_schema(self) -> dict[str, Any]:
        """Expose both schemas to the demo UI without changing their ownership."""

        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.input_schema,
            "output_schema": self.output_schema,
            "owner": "MCP server",
            "source": "tools/list",
            "agent_executor": "Client.call_tool(name, arguments)",
        }


class MCPWireObserver:
    """Capture the real MCP HTTP exchange for the demo UI and shared trace.

    These hooks observe requests produced by the SDK; they do not construct MCP
    JSON-RPC messages themselves. That distinction is proof that the harness calls
    a stable client API instead of maintaining a custom wire adapter per tool.
    """

    def __init__(self, emit: Emit, protocol: Protocol):
        self.emit = emit
        self.protocol = protocol
        self.serving_pods: list[str] = []
        self.session_ids: list[str] = []

    async def on_request(self, request: httpx2.Request) -> None:
        """Translate an outgoing SDK request into a readable timeline event."""

        payload = _json_or_text(request.content)
        # A body-less call is the SSE/DELETE transport leg, not a JSON-RPC method. Name it
        # the way the server middleware does so both sides show the same verb.
        method = (
            str(payload.get("method") or TRANSPORT_METHOD)
            if isinstance(payload, dict)
            else TRANSPORT_METHOD
        )
        event_type, phase = _request_event(method)
        await self.emit(
            event_type,
            phase,
            _request_title(method),
            {
                "captured": "actual HTTP request generated by the official MCP Python SDK 2.0.0",
                "protocol_path": self.protocol,
                "mcp_method": method,
                "request": {
                    "method": request.method,
                    "url": str(request.url),
                    "headers": _safe_headers(request.headers),
                    "body": payload,
                },
            },
        )

    async def on_response(self, response: httpx2.Response) -> None:
        """Capture the response body plus routing/session evidence from headers."""

        # Event hooks must read the streaming body before the normal caller can
        # inspect it; httpx keeps the buffered bytes available to the MCP SDK.
        content = await response.aread()
        payload = _json_or_text(content)
        request_payload = _json_or_text(response.request.content)
        method = (
            str(request_payload.get("method") or TRANSPORT_METHOD)
            if isinstance(request_payload, dict)
            else TRANSPORT_METHOD
        )
        headers = _safe_headers(response.headers)
        serving_pod = response.headers.get("x-demo-serving-pod", "")
        session_id = response.headers.get("mcp-session-id", "")
        # Different serving Pod names across one stateless run demonstrate that
        # protocol state is not pinning the client to a particular replica.
        if serving_pod and serving_pod not in self.serving_pods:
            self.serving_pods.append(serving_pod)
        if session_id and session_id not in self.session_ids:
            self.session_ids.append(session_id)
        event_type, phase = _response_event(method)
        await self.emit(
            event_type,
            phase,
            _response_title(method, response.status_code),
            {
                "captured": "actual HTTP response returned by the selected MCP server Pod",
                "protocol_path": self.protocol,
                "mcp_method": method,
                "serving_pod": serving_pod or None,
                "session_id_present": bool(session_id),
                "response": {
                    "status_code": response.status_code,
                    "headers": headers,
                    "body": payload,
                },
            },
        )


class ProtocolHarness:
    """Join the model tool-calling API to one configured MCP protocol route.

    The harness never imports Kubernetes tool handlers. It learns tool names and
    schemas from the server, keeps the execution route, and uses the same generic
    validation/dispatch path for every discovered tool. Adding a tool to either
    configured server therefore needs no corresponding code in this live path.

    Connecting another server is a separate host concern: supply its endpoint,
    credentials and routing/policy configuration, then reuse this client path.
    """

    def __init__(self, telemetry: Telemetry):
        self.telemetry = telemetry
        # MCP connection configuration. The demo names two routes so the UI can
        # compare legacy session affinity with the newer stateless behavior.
        self.legacy_url = os.environ.get(
            "MCP_LEGACY_URL", "http://ops-mcp-legacy.mcp-stateless-demo.svc.cluster.local:8080/mcp"
        )
        self.stateless_url = os.environ.get(
            "MCP_STATELESS_URL",
            "http://ops-mcp-stateless.mcp-stateless-demo.svc.cluster.local:8080/mcp",
        )
        self.ollama_url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
        self.ollama_model = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
        self.ollama_timeout = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "240"))
        self.demo_delay = float(os.environ.get("DEMO_EVENT_DELAY_SECONDS", "0.2"))

        # Effective catalog and tool -> owning-client route. The presentation shows
        # this as harness state built from tools/list rather than handwritten tools.
        self.tools_by_protocol: dict[Protocol, dict[str, DiscoveredTool]] = {
            "legacy": {},
            "stateless": {},
        }
        self.discovered_at: dict[Protocol, float | None] = {"legacy": None, "stateless": None}

        # Metrics belong to the host's end-to-end operational view. MCP spans are
        # correlated into that view, but MCP does not own the whole agent trace.
        self.run_counter = telemetry.meter.create_counter("mcp.demo.runs")
        self.tool_counter = telemetry.meter.create_counter("mcp.demo.tool.calls")
        self.llm_duration = telemetry.meter.create_histogram("mcp.demo.llm.duration", unit="s")

    def endpoint(self, protocol: Protocol) -> str:
        """Resolve the selected demo route to its configured MCP endpoint."""

        return self.legacy_url if protocol == "legacy" else self.stateless_url

    def tool_schemas(self, protocol: Protocol) -> list[dict[str, Any]]:
        """Return the discovered catalog in the explanatory UI's JSON shape."""

        return [tool.public_schema() for tool in self.tools_by_protocol[protocol].values()]

    async def refresh_tools(self, protocol: Protocol) -> list[dict[str, Any]]:
        """Refresh discovery without starting an agent conversation.

        This is the same generic ``tools/list`` path used during a run. A UI refresh,
        cache expiry or list-changed notification can therefore replace the catalog
        without adding code for the individual tools returned by the server.
        """

        # The refresh API has no live run timeline, so satisfy the client observer
        # with a no-op event sink and retain normal logs/metrics.
        async def ignore(_: str, __: str, ___: str, ____: dict[str, Any] | None = None) -> None:
            return None

        async with self._client(protocol, ignore) as (client, observer):
            result = await client.list_tools(cache_mode="refresh")
            self._store_tools(protocol, result.tools)
            # Discovery outside a run has no event stream to write to, so it logs directly.
            # Read the client while the session is still open: its attributes are not
            # available once the context manager has closed it.
            self.telemetry.logger.info(
                "Harness refreshed the tool catalog outside a run",
                extra={
                    "protocol_path": protocol,
                    "endpoint": self.endpoint(protocol),
                    "negotiated_version": client.protocol_version,
                    "tool_count": len(result.tools),
                    "serving_pod": observer.serving_pods[-1] if observer.serving_pods else None,
                },
            )
        return self.tool_schemas(protocol)

    async def execute(self, record: RunRecord, emit: Emit) -> tuple[str, int, int, list[str], str]:
        """Execute the presentation's connect -> discover -> ReAct sequence."""

        # Prompts and conversation history are harness responsibilities. They use
        # the model provider's message contract—not the MCP protocol.
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are the guided agent in an MCP protocol demonstration. The harness, not you, "
                    "executes tools. Use exactly one discovered tool per turn. First inspect workloads, "
                    "then inspect Pod readiness and restarts. Base the final answer only on observations. "
                    "Do not discuss transport metadata in the operations answer."
                ),
            },
            {"role": "user", "content": record.question},
        ]
        observations: dict[str, dict[str, Any]] = {}
        used_tools: list[str] = []
        self.run_counter.add(1, {"mcp.protocol.path": record.protocol, "agent.mode": record.mode})

        # One trace ID follows the user request across harness, model, MCP server and
        # Kubernetes backend, matching the full-interaction slide and Jaeger demo.
        with requested_trace_id(record.trace_id):
            with self.telemetry.tracer.start_as_current_span(
                "agent.run",
                attributes={
                    "agent.name": "mcp-protocol-agent",
                    "agent.orchestration.pattern": "react",
                    "agent.run.id": record.run_id,
                    "agent.mode": record.mode,
                    "mcp.protocol.path": record.protocol,
                    "user.question": record.question,
                },
            ) as root:
                await emit(
                    "run.started",
                    "run",
                    "Comparison harness accepted the run",
                    {"protocol": record.protocol, "mode": record.mode},
                )
                try:
                    # A · CONNECT / BOOTSTRAP
                    # Entering Client performs the protocol lifecycle work. Legacy
                    # uses initialize + a session; the stateless path can discover
                    # support without creating protocol session affinity.
                    with self.telemetry.tracer.start_as_current_span(
                        "mcp.bootstrap",
                        attributes={
                            "mcp.protocol.path": record.protocol,
                            "server.address": self.endpoint(record.protocol),
                        },
                    ):
                        await emit(
                            "mcp.bootstrap.started",
                            "connect",
                            "Harness opened the selected MCP protocol path",
                            {
                                "protocol": record.protocol,
                                "endpoint": self.endpoint(record.protocol),
                                "client_mode": "legacy" if record.protocol == "legacy" else "auto",
                                "connection_strategy": (
                                    "fresh HTTP connection per request for visible replica selection"
                                    if record.protocol == "stateless"
                                    else "normal stateful Streamable HTTP connection"
                                ),
                            },
                        )
                        async with self._client(record.protocol, emit) as (client, observer):
                            record.negotiated_version = client.protocol_version
                            bootstrap_result = (
                                client.session.initialize_result
                                if record.protocol == "legacy"
                                else client.session.discover_result
                            )
                            await emit(
                                "mcp.bootstrap.completed",
                                "connect",
                                f"SDK selected MCP {client.protocol_version}",
                                {
                                    "protocol": record.protocol,
                                    "negotiated_version": client.protocol_version,
                                    "bootstrap": "initialize" if record.protocol == "legacy" else "server/discover",
                                    "sdk_result": _model_dump(bootstrap_result),
                                    "session_id_observed": bool(observer.session_ids),
                                },
                            )

                            # A · DISCOVER / REGISTER
                            # Registration here means storing server-owned metadata
                            # and its route. It does not bind a local Python handler.
                            with self.telemetry.tracer.start_as_current_span(
                                "mcp.discover.tools",
                                attributes={
                                    "mcp.method.name": "tools/list",
                                    "mcp.protocol.version": client.protocol_version,
                                },
                            ):
                                # Refresh once at the start of this run so this conversation
                                # uses the server's current catalog rather than stale schemas.
                                tools_result = await client.list_tools(cache_mode="refresh")
                                self._store_tools(record.protocol, tools_result.tools)
                                await emit(
                                    "registry.updated",
                                    "discover",
                                    f"Harness registered {len(tools_result.tools)} server-owned tools",
                                    {
                                        "tools": self.tool_schemas(record.protocol),
                                        "source": self.endpoint(record.protocol),
                                        "protocol": record.protocol,
                                        "sdk_result": _model_dump(tools_result),
                                    },
                                )

                            # B + C · REASON / ACT / OBSERVE / DECIDE
                            # The harness, not MCP, owns loop count and termination.
                            for iteration in range(1, 7):
                                record.iterations = iteration
                                with self.telemetry.tracer.start_as_current_span(
                                    "react.iteration",
                                    attributes={
                                        "react.iteration.index": iteration,
                                        "react.phase": "loop",
                                        "mcp.protocol.version": client.protocol_version,
                                    },
                                ):
                                    await emit(
                                        "react.iteration.started",
                                        "reason",
                                        f"ReAct iteration {iteration}",
                                        {
                                            "message_count": len(messages),
                                            "observation_count": len(observations),
                                        },
                                    )
                                    llm_result = await self._reason(
                                        messages,
                                        iteration,
                                        record.mode,
                                        record.protocol,
                                        used_tools,
                                        observations,
                                        emit,
                                    )
                                    # This is the model provider's assistant message.
                                    # A proposed function call is not yet an MCP call.
                                    messages.append(llm_result.message)
                                    if not llm_result.tool_calls:
                                        # No proposal means the model has produced the
                                        # grounded final answer, so the harness stops.
                                        answer = llm_result.message.get("content", "") or "No final answer returned."
                                        await emit(
                                            "react.decision",
                                            "decide",
                                            "Harness stopped the loop",
                                            {"decision": "stop", "reason": llm_result.finish_reason},
                                        )
                                        root.set_attribute("agent.iterations", iteration)
                                        root.set_attribute("agent.tool_call_count", len(used_tools))
                                        return (
                                            answer,
                                            iteration,
                                            len(used_tools),
                                            observer.serving_pods,
                                            client.protocol_version,
                                        )

                                    call = llm_result.tool_calls[0]
                                    result = await self._dispatch(client, record.protocol, call, emit)
                                    used_tools.append(call.name)
                                    observations[call.name] = result
                                    # A tool result is not the final chat answer. Feed it back as
                                    # a model-visible observation for the next ReAct iteration.
                                    messages.append(
                                        {
                                            "role": "tool",
                                            "tool_call_id": call.id,
                                            "name": call.name,
                                            "tool_name": call.name,
                                            "content": json.dumps(result, sort_keys=True),
                                        }
                                    )
                                    await emit(
                                        "observation.appended",
                                        "observe",
                                        f"{call.name} result became the next model observation",
                                        {
                                            "tool": call.name,
                                            "observation": result,
                                            "model_visible_message": messages[-1],
                                        },
                                    )
                                    await emit(
                                        "react.decision",
                                        "decide",
                                        "Harness continued the loop",
                                        {"decision": "continue"},
                                    )
                    # The iteration budget is harness policy, independent of MCP.
                    raise RuntimeError("agent exceeded max_iterations=6")
                except Exception as exc:
                    # Record application failures on the shared root span so Jaeger
                    # presents the failed boundary in the same end-to-end trace.
                    root.record_exception(exc)
                    root.set_status(Status(StatusCode.ERROR, str(exc)))
                    self.telemetry.logger.exception("Protocol comparison run failed", extra={"run_id": record.run_id})
                    raise

    @asynccontextmanager
    async def _client(
        self, protocol: Protocol, emit: Emit
    ) -> AsyncIterator[tuple[Client, MCPWireObserver]]:
        """Open one official MCP client over Streamable HTTP.

        This is the reusable interface replacing per-tool HTTP adapters: callers use
        ``list_tools`` and ``call_tool`` regardless of the discovered tool's backend.
        Endpoint/auth selection remains configuration owned by the host.
        """

        observer = MCPWireObserver(emit, protocol)
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(30.0, read=120.0),
            follow_redirects=True,
            limits=httpx2.Limits(
                max_connections=20,
                # Disabling keep-alive is a demo choice that makes Kubernetes Service
                # load balancing across stateless replicas visible on successive calls.
                max_keepalive_connections=0 if protocol == "stateless" else 10,
            ),
            headers={"user-agent": "mcp-protocol-agent/0.1.0"},
            event_hooks={"request": [observer.on_request], "response": [observer.on_response]},
        ) as http_client:
            # The SDK transport owns HTTP/SSE framing and JSON-RPC serialization.
            transport = streamable_http_client(
                self.endpoint(protocol),
                http_client=http_client,
                terminate_on_close=False,
            )
            # "auto" selects the current stateless lifecycle; legacy forces the
            # older initialize/session behavior for the comparison panel.
            client_mode = "legacy" if protocol == "legacy" else "auto"
            async with Client(
                transport,
                mode=client_mode,
                read_timeout_seconds=120,
                client_info=Implementation(name="mcp-protocol-agent", version="0.1.0"),
            ) as client:
                yield client, observer

    def _store_tools(self, protocol: Protocol, tools: list[Tool]) -> None:
        """Replace the protocol's registry with the latest server-owned catalog."""

        discovered = [DiscoveredTool.from_sdk(tool) for tool in tools]
        self.tools_by_protocol[protocol] = {tool.name: tool for tool in discovered}
        self.discovered_at[protocol] = time.time()

    async def _reason(
        self,
        messages: list[dict[str, Any]],
        iteration: int,
        mode: Mode,
        protocol: Protocol,
        used_tools: list[str],
        observations: dict[str, dict[str, Any]],
        emit: Emit,
    ) -> LLMResult:
        """Ask the model for either a tool proposal or a final answer.

        This method is the model boundary in the presentation. It sends no MCP
        messages; it uses Ollama's inference/tool-calling API.
        """

        # This registry came from MCP tools/list. No tool names or argument schemas
        # are hard-coded into the live Ollama request path.
        tools = list(self.tools_by_protocol[protocol].values())
        request_payload = {
            "model": self.ollama_model if mode == "ollama" else "deterministic-react-driver",
            "messages": normalize_ollama_messages(json.loads(json.dumps(messages))),
            "tools": [tool.llm_schema() for tool in tools],
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "seed": 7},
        }
        provider = "ollama" if mode == "ollama" else "deterministic protocol driver"
        endpoint = f"{self.ollama_url}/api/chat" if mode == "ollama" else "in-process://mock"
        started = time.perf_counter()
        with self.telemetry.tracer.start_as_current_span(
            "llm.reason",
            kind=SpanKind.CLIENT,
            attributes={
                "react.phase": "reason",
                "react.iteration.index": iteration,
                "gen_ai.provider.name": provider,
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": request_payload["model"],
                "gen_ai.request.tool_count": len(tools),
                "mcp.protocol.path": protocol,
            },
        ) as span:
            await emit(
                "llm.request",
                "reason",
                "Harness sent messages and discovered schemas to the model",
                {
                    "provider": provider,
                    "endpoint": endpoint,
                    "request": request_payload,
                    "schema_source": "live MCP tools/list response",
                },
            )
            if mode == "ollama":
                headers = {"content-type": "application/json"}
                # Propagate the current trace to the model-provider HTTP call.
                propagate.inject(headers)
                async with httpx2.AsyncClient(timeout=self.ollama_timeout) as client:
                    response = await client.post(endpoint, json=request_payload, headers=headers)
                    response.raise_for_status()
                    provider_response = response.json()
                # Ollama returns a model proposal. _dispatch later turns an approved
                # proposal into MCP; the model itself never contacts the MCP server.
                result = parse_ollama_response(provider_response, iteration=iteration)
                span.set_attribute("http.response.status_code", response.status_code)
            else:
                await asyncio.sleep(max(self.demo_delay, 0.05))
                result = self._mock_complete(iteration, used_tools, observations, tools)
                provider_response = {
                    "provider": provider,
                    "message": result.message,
                    "finish_reason": result.finish_reason,
                    "note": "Deterministic rehearsal uses the same discovered schemas and harness dispatch path.",
                }
            duration = time.perf_counter() - started
            self.llm_duration.record(duration, {"agent.mode": mode, "mcp.protocol.path": protocol})
            span.set_attribute("gen_ai.response.finish_reasons", result.finish_reason)
            details: dict[str, Any] = {
                "duration_ms": round(duration * 1000, 1),
                "finish_reason": result.finish_reason,
                "usage": result.usage,
                "response": provider_response,
            }
            if result.tool_calls:
                call = result.tool_calls[0]
                details.update({"tool": call.name, "arguments": call.arguments})
                title = f"Model proposed {call.name}"
            else:
                details["answer"] = result.message.get("content", "")
                title = "Model returned the final operations answer"
            await emit("llm.response", "reason", title, details)
            return result

    def _mock_complete(
        self,
        iteration: int,
        used_tools: list[str],
        observations: dict[str, dict[str, Any]],
        tools: list[DiscoveredTool],
    ) -> LLMResult:
        # Rehearsal mode is intentionally deterministic for presentations. Unlike
        # the Ollama path above, its preferred tool order and sample arguments are
        # demo-specific and must be updated when the rehearsal scenario changes.
        preferred = ["list_workloads", "get_pod_status"]
        available = {tool.name for tool in tools}
        next_tool = next((name for name in preferred if name in available and name not in used_tools), None)
        if next_tool:
            arguments = {} if next_tool == "list_workloads" else {"label_selector": ""}
            message = {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": next_tool, "arguments": arguments}}],
            }
            return LLMResult(
                message=message,
                tool_calls=[ToolCall(f"mock_{iteration}_{next_tool}", next_tool, arguments)],
                finish_reason="tool_calls",
                usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
            )
        answer = _summarize_observations(observations)
        return LLMResult(
            message={"role": "assistant", "content": answer},
            tool_calls=[],
            finish_reason="stop",
            usage={"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )

    async def _dispatch(
        self,
        client: Client,
        protocol: Protocol,
        call: ToolCall,
        emit: Emit,
    ) -> dict[str, Any]:
        """Govern a model proposal, invoke its owning MCP client, and normalize it."""

        with self.telemetry.tracer.start_as_current_span(
            "tool.dispatch",
            attributes={
                "react.phase": "act",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": call.name,
                "tool.source": "mcp_discovery",
                "mcp.protocol.path": protocol,
            },
        ):
            # Treat the model's proposal as untrusted: it may name a tool the MCP
            # server never advertised or invent arguments that violate its schema.
            tool = self.tools_by_protocol[protocol].get(call.name)
            if tool is None:
                self.telemetry.logger.warning(
                    "Harness rejected the model proposal: unknown tool",
                    extra={"tool": call.name, "protocol_path": protocol},
                )
                raise ValueError(f"model proposed a tool not present in tools/list: {call.name}")

            # Validate generically against the exact JSON Schema discovered from
            # the server; adding a normal MCP tool does not require custom checks.
            errors = sorted(
                Draft202012Validator(tool.input_schema).iter_errors(call.arguments),
                key=lambda error: list(error.path),
            )
            if errors:
                self.telemetry.logger.warning(
                    "Harness rejected the model proposal: arguments failed the server-owned schema",
                    extra={
                        "tool": call.name,
                        "protocol_path": protocol,
                        "validation_error": errors[0].message,
                    },
                )
                raise ValueError(f"arguments failed the server-owned schema: {errors[0].message}")
            await emit(
                "tool.validated",
                "act",
                "Harness validated the model-proposed arguments",
                {"tool": call.name, "arguments": call.arguments, "schema": tool.input_schema},
            )

            # The MCP SDK serializes this as tools/call and decodes the response
            # into a CallToolResult containing content, structuredContent and error state.
            result = await client.call_tool(call.name, call.arguments)
            payload = _call_result_payload(result)

            # The MCP SDK has decoded the wire response and validated advertised
            # structured output. The harness now selects the model-facing payload;
            # this compatibility normalization is separate from SDK validation.
            self.tool_counter.add(
                1,
                {
                    "mcp.protocol.path": protocol,
                    "mcp.protocol.version": client.protocol_version,
                    "gen_ai.tool.name": call.name,
                },
            )
            await emit(
                "mcp.tool.result",
                "act",
                f"MCP SDK decoded the {call.name} response",
                {
                    "tool": call.name,
                    "arguments": call.arguments,
                    "sdk_result": _model_dump(result),
                    "normalized_result": payload,
                    "is_error": result.is_error,
                },
            )
            if result.is_error:
                # MCP error state becomes an application failure in this simple demo;
                # a production harness could instead retry or let the model recover.
                raise RuntimeError(f"MCP tool {call.name} returned an error: {payload}")
            return payload


class RunManager:
    """Queue runs and stream their explanatory events to the browser.

    This class is demo-application plumbing, not an MCP client responsibility. It
    makes the architectural sequence easy to watch while keeping concurrent browser
    requests from starting overlapping walkthroughs in the single demo worker.
    """

    def __init__(self, harness: ProtocolHarness):
        self.harness = harness
        self.records: dict[str, RunRecord] = {}
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=20)
        self.worker_task: asyncio.Task[None] | None = None
        self.jaeger_base_url = os.environ.get("JAEGER_UI_BASE_URL", "http://jaeger.localtest.me")

    async def start(self) -> None:
        """Start the application worker that executes queued harness runs."""

        if self.worker_task is None:
            self.worker_task = asyncio.create_task(self._worker(), name="mcp-protocol-run-worker")

    async def stop(self) -> None:
        """Stop the application worker during API shutdown."""

        if self.worker_task is not None:
            self.worker_task.cancel()
            try:
                await self.worker_task
            except asyncio.CancelledError:
                pass
            self.worker_task = None

    async def create(self, question: str, mode: Mode, protocol: Protocol) -> RunRecord:
        """Create an application run and enqueue it without blocking the UI request."""

        # IDs are generated by the harness application. They correlate its own run
        # state and telemetry; they are not MCP session identifiers.
        record = RunRecord(
            run_id=secrets.token_hex(8),
            trace_id=secrets.token_hex(16),
            question=question,
            mode=mode,
            protocol=protocol,
        )
        self.records[record.run_id] = record
        await self._append(
            record,
            "run.queued",
            "run",
            "Run queued",
            {"queue_depth": self.queue.qsize(), "protocol": protocol, "mode": mode},
        )
        try:
            self.queue.put_nowait(record.run_id)
        except asyncio.QueueFull:
            del self.records[record.run_id]
            raise
        return record

    def get(self, run_id: str) -> RunRecord | None:
        """Look up harness-owned run state for the status and event APIs."""

        return self.records.get(run_id)

    async def events(self, record: RunRecord, after_id: int = 0) -> AsyncIterator[RunEvent | None]:
        """Yield timeline events after a cursor, with ``None`` as an SSE heartbeat."""

        cursor = after_id
        while True:
            heartbeat = False
            async with record.condition:
                available = [event for event in record.events if event.id > cursor]
                if not available and record.status in TERMINAL_STATES:
                    return
                if not available:
                    try:
                        await asyncio.wait_for(record.condition.wait(), timeout=12)
                    except TimeoutError:
                        # Keep the browser-facing event stream alive while a model or
                        # tool call is still running. This SSE is the demo UI stream,
                        # not an MCP Streamable HTTP response stream.
                        heartbeat = True
            if heartbeat:
                yield None
                continue
            if not available:
                continue
            for event in available:
                cursor = event.id
                yield event

    async def _worker(self) -> None:
        """Run queued conversations serially and persist their terminal state."""

        while True:
            run_id = await self.queue.get()
            record = self.records[run_id]
            record.status = "running"
            record.updated_at = time.time()
            try:
                # Adapt ProtocolHarness.emit into this record's event timeline. The
                # harness stays independent of the browser/API implementation.
                answer, iterations, tool_calls, serving_pods, version = await self.harness.execute(
                    record,
                    lambda event_type, phase, title, details=None: self._append(
                        record, event_type, phase, title, details
                    ),
                )
                record.answer = answer
                record.iterations = iterations
                record.tool_calls = tool_calls
                record.serving_pods = serving_pods
                record.negotiated_version = version
                record.status = "completed"
                await self._append(
                    record,
                    "run.completed",
                    "run",
                    "Run completed",
                    {
                        "answer": answer,
                        "iterations": iterations,
                        "tool_calls": tool_calls,
                        "serving_pods": serving_pods,
                        "negotiated_version": version,
                    },
                )
            except Exception as exc:
                record.error = str(exc)
                record.status = "failed"
                await self._append(record, "run.failed", "run", "Run failed", {"error": str(exc)})
            finally:
                record.updated_at = time.time()
                self.queue.task_done()

    async def _append(
        self,
        record: RunRecord,
        event_type: str,
        phase: str,
        title: str,
        details: dict[str, Any] | None,
    ) -> None:
        """Correlate one logical step across trace, logs and the browser timeline."""

        span = trace.get_current_span()
        context = span.get_span_context()
        enriched = dict(details or {})
        enriched.setdefault("trace_id", record.trace_id)
        if context.is_valid:
            enriched["span_id"] = trace.format_span_id(context.span_id)
            # These are the values shown as event and demo.event.title in Jaeger's
            # span event/GenAI views; the harness supplies them explicitly here.
            span.add_event(event_type, {"demo.event.title": title})

        # Every step of the agent loop passes through here, so this single line is what
        # makes the user -> harness -> model -> MCP -> backend sequence readable in logs.
        fields = {
            "run_id": record.run_id,
            # Explicit so queued events, which run outside the run's span, still correlate.
            "trace_id": record.trace_id,
            "mcp_direction": _direction(event_type),
            "run_event": event_type,
            "run_phase": phase,
            "protocol_path": record.protocol,
            **_log_fields(enriched),
        }
        if event_type == "run.queued":
            fields["question"] = record.question[:200]
        self.harness.telemetry.logger.info(title, extra=fields)
        event = RunEvent(
            id=len(record.events) + 1,
            type=event_type,
            phase=phase,
            title=title,
            timestamp=time.time(),
            details=enriched,
        )
        # Wake every connected browser stream after the event is safely appended.
        async with record.condition:
            record.events.append(event)
            record.updated_at = event.timestamp
            record.condition.notify_all()


def _log_fields(details: dict[str, Any]) -> dict[str, Any]:
    """Flatten safe, useful event details into structured console-log fields.

    Large bodies remain in the UI event and trace instead of flooding stdout.
    """

    fields: dict[str, Any] = {
        key: value
        for key, value in details.items()
        if key in LOGGED_EVENT_FIELDS and isinstance(value, (str, int, float, bool))
    }
    tools = details.get("tools")
    if isinstance(tools, list):
        fields["tool_count"] = len(tools)
    serving_pods = details.get("serving_pods")
    if isinstance(serving_pods, list):
        # The point of the stateless path: how many replicas served one run.
        fields["serving_pods"] = ",".join(str(pod) for pod in serving_pods)
        fields["serving_pod_count"] = len(serving_pods)
    arguments = details.get("arguments")
    if isinstance(arguments, dict):
        fields["tool_arguments"] = json.dumps(arguments, sort_keys=True)
    request = details.get("request")
    if isinstance(request, dict) and "url" in request:
        fields["http_request_method"] = str(request.get("method", ""))
        fields["http_url"] = str(request.get("url", ""))
        body = request.get("body")
        if isinstance(body, dict) and "id" in body:
            fields["jsonrpc_id"] = body["id"]
    response = details.get("response")
    if isinstance(response, dict) and "status_code" in response:
        fields["http_status_code"] = response.get("status_code")
        body = response.get("body")
        if isinstance(body, dict) and "id" in body:
            fields["jsonrpc_id"] = body["id"]
    return fields


def _direction(event_type: str) -> str:
    """Which way an MCP message travelled, for the console verb column."""
    if not event_type.startswith("mcp."):
        return ""
    if event_type.endswith((".request", ".notification")):
        return "request"
    if event_type.endswith((".response", ".ack")):
        return "response"
    return ""


def _request_event(method: str) -> tuple[str, str]:
    """Map an observed JSON-RPC request to its presentation event and phase."""

    return {
        "initialize": ("mcp.initialize.request", "connect"),
        "notifications/initialized": ("mcp.initialized.notification", "connect"),
        "server/discover": ("mcp.server_discover.request", "connect"),
        "tools/list": ("mcp.tools_list.request", "discover"),
        "tools/call": ("mcp.tools_call.request", "act"),
    }.get(method, ("mcp.wire.request", "act"))


def _response_event(method: str) -> tuple[str, str]:
    """Map an observed JSON-RPC response to its presentation event and phase."""

    return {
        "initialize": ("mcp.initialize.response", "connect"),
        "notifications/initialized": ("mcp.initialized.ack", "connect"),
        "server/discover": ("mcp.server_discover.response", "connect"),
        "tools/list": ("mcp.tools_list.response", "discover"),
        "tools/call": ("mcp.tools_call.response", "act"),
    }.get(method, ("mcp.wire.response", "act"))


def _request_title(method: str) -> str:
    """Give each captured SDK request a developer-readable timeline title."""

    return {
        "initialize": "Client sent the legacy initialize handshake",
        "notifications/initialized": "Client confirmed legacy initialization",
        "server/discover": "Client probed server/discover without creating a session",
        "tools/list": "Client requested the server-owned tool catalog",
        "tools/call": "MCP client sent tools/call",
    }.get(method, f"Client sent MCP {method}")


def _response_title(method: str, status: int) -> str:
    """Give each captured server response a developer-readable timeline title."""

    return {
        "initialize": "Server negotiated capabilities and issued a session",
        "notifications/initialized": "Server accepted the initialized notification",
        "server/discover": "Server advertised modern protocol support",
        "tools/list": "Server returned tool names and JSON Schemas",
        "tools/call": "Server Pod returned the tool observation",
    }.get(method, f"Server answered MCP {method}") + f" / HTTP {status}"


def _safe_headers(headers: Any) -> dict[str, str]:
    """Keep protocol/routing headers while excluding credentials and unrelated data."""

    fixed = {
        "accept",
        "content-type",
        "mcp-protocol-version",
        "mcp-session-id",
        "traceparent",
        "tracestate",
        "user-agent",
        "x-demo-serving-pod",
        "x-demo-deployment",
        "x-demo-protocol-path",
    }
    return {
        key: value
        for key, value in headers.items()
        if key.lower() in fixed or key.lower().startswith("mcp-") or key.lower().startswith("x-mcp-")
    }


def _json_or_text(content: bytes) -> Any:
    """Decode captured wire content for display without assuming every leg is JSON."""

    if not content:
        return None
    try:
        return json.loads(content)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return content.decode("utf-8", errors="replace")


def _model_dump(value: Any) -> Any:
    """Convert MCP SDK models to their JSON/wire aliases for the explanation UI."""

    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump(by_alias=True, mode="json", exclude_none=True)
    return value


def _call_result_payload(result: CallToolResult) -> dict[str, Any]:
    """Normalize the MCP result into the dictionary sent back to the model.

    Modern MCP servers can return structuredContent directly. The text fallbacks
    keep older or text-only servers usable, but do not enforce outputSchema.
    """

    # Prefer the typed/structured channel when the server supplied it.
    if isinstance(result.structured_content, dict):
        return result.structured_content
    if result.structured_content is not None:
        return {"content": result.structured_content}

    # Otherwise collect text blocks and decode JSON when possible. Plain text is
    # wrapped so every observation still has a predictable dictionary container.
    text_parts = [getattr(block, "text", "") for block in result.content if getattr(block, "type", "") == "text"]
    text = "\n".join(part for part in text_parts if part)
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"content": parsed}
    except json.JSONDecodeError:
        return {"content": text}


def _summarize_observations(observations: dict[str, dict[str, Any]]) -> str:
    """Produce the deterministic rehearsal answer from its two demo observations.

    The real Ollama path asks the model to synthesize the final answer instead. This
    function is intentionally scenario-specific and is not part of MCP discovery or
    generic tool execution.
    """

    workload_result = observations.get("list_workloads") or {}
    pod_result = observations.get("get_pod_status") or {}
    workloads = workload_result.get("workloads") or []
    pods = pod_result.get("pods") or []
    healthy_workloads = sum(1 for workload in workloads if workload.get("healthy"))
    ready_pods = sum(1 for pod in pods if pod.get("ready") and pod.get("phase") == "Running")
    restarts = sum(int(pod.get("total_restarts") or 0) for pod in pods)
    unhealthy_names = [workload.get("name", "unknown") for workload in workloads if not workload.get("healthy")]
    summary = (
        f"The mcp-stateless-demo namespace has {len(workloads)} Deployments; "
        f"{healthy_workloads} have all desired replicas ready. "
        f"{ready_pods} of {len(pods)} Pods are Running and ready, with {restarts} total container restarts."
    )
    if unhealthy_names:
        summary += f" Workloads needing attention: {', '.join(unhealthy_names)}."
    else:
        summary += " No workload readiness gaps were observed."
    return summary
