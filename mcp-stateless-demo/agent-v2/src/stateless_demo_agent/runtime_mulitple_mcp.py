"""Reference harness that connects to Kubernetes MCP and Jira MCP together.

This file is intentionally separate from ``runtime.py`` so the currently deployed
protocol-comparison demo keeps working unchanged. It answers a different question:
what code does a host need in order to combine tools from two MCP servers?

The important result is visible in the design below:

* connection configuration is per MCP server;
* discovery, JSON Schema validation, invocation and result handling stay generic;
* the effective catalog records which client owns each discovered tool;
* no Kubernetes or Jira tool name, input schema, REST route or result shape appears
  in the live model/dispatch path.

Use Ollama mode to let the model select Jira tools. The inherited deterministic
rehearsal remains intentionally tied to the original Kubernetes presentation flow.

The filename preserves the spelling requested for the walkthrough. To activate this
implementation, ``api.py`` would instantiate ``MultipleMCPProtocolHarness`` instead
of ``ProtocolHarness``. This file does not make that switch automatically.
"""

from __future__ import annotations

import json
import os
import time
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal

import httpx2
from demo_common.telemetry import Telemetry, requested_trace_id
from jsonschema import Draft202012Validator
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import Implementation, Tool
from opentelemetry.trace import Status, StatusCode

# Reuse the existing demo's model loop types, wire observer and result normalizer.
# This is deliberate: adding another MCP server should not duplicate those layers.
from .llm import ToolCall
from .runtime import (
    DiscoveredTool,
    Emit,
    MCPWireObserver,
    Protocol,
    ProtocolHarness,
    RunRecord,
    _call_result_payload,
    _model_dump,
)


# The official client currently needs to know which lifecycle mode to use for a
# connection. Kubernetes uses the selected comparison path; Jira normally uses the
# current automatic/stateless behavior.
ClientMode = Literal["auto", "legacy"]


@dataclass(frozen=True)
class MCPServerConfig:
    """Everything the host needs to open one standard MCP connection.

    Notice what is absent: tool names and tool schemas. Those arrive later from
    ``tools/list`` and therefore do not belong in connection configuration.
    """

    server_id: str
    url: str
    client_mode: ClientMode = "auto"
    headers: dict[str, str] = field(default_factory=dict)
    disable_keepalive: bool = False


@dataclass(frozen=True)
class ToolRoute:
    """One discovered tool plus the MCP client that can execute it.

    The model sees the tool definition. The harness retains ``server_id`` privately
    so a model proposal can be routed to Kubernetes or Jira without either backend
    leaking a custom client API into the reasoning loop.
    """

    server_id: str
    tool: DiscoveredTool


class MultipleMCPProtocolHarness(ProtocolHarness):
    """Run one effective tool catalog backed by Kubernetes MCP and Jira MCP.

    ``ProtocolHarness`` already implements the generic model boundary, metrics,
    deterministic rehearsal and result normalization. This subclass changes only
    the connection/discovery/routing pieces needed for multiple MCP servers.
    """

    def __init__(self, telemetry: Telemetry):
        # Initialize the existing Kubernetes endpoint, Ollama and telemetry settings.
        # This also creates the normal ``tools_by_protocol`` dictionary consumed by
        # the inherited, schema-driven ``_reason`` method.
        super().__init__(telemetry)

        # Jira is an additional MCP connection. Its URL is ordinary configuration;
        # the token should be injected from a Kubernetes Secret, never a ConfigMap.
        self.jira_url = os.environ.get("JIRA_MCP_URL", "").strip()
        self.jira_token = os.environ.get("JIRA_MCP_TOKEN", "").strip()

        # Keep the owner route beside the generic discovered-tool registry. The
        # inherited model path reads ``tools_by_protocol``; dispatch reads this map.
        self.tool_routes_by_protocol: dict[Protocol, dict[str, ToolRoute]] = {
            "legacy": {},
            "stateless": {},
        }

    def server_configs(self, protocol: Protocol) -> list[MCPServerConfig]:
        """Build the two connection descriptions used for this run.

        Only endpoint/lifecycle/authentication differ between servers. Both use the
        same official MCP ``Client``, ``list_tools`` and ``call_tool`` interfaces.
        """

        # Fail clearly rather than silently running a one-server demonstration when
        # this explicitly named two-server harness is selected.
        if not self.jira_url:
            raise RuntimeError("JIRA_MCP_URL is required by MultipleMCPProtocolHarness")

        # The Kubernetes route preserves the existing legacy-versus-stateless demo.
        # Disabling keep-alive on the stateless path merely makes replica balancing
        # visible; it is not required for ordinary MCP correctness.
        kubernetes = MCPServerConfig(
            server_id="kubernetes",
            url=self.endpoint(protocol),
            client_mode="legacy" if protocol == "legacy" else "auto",
            disable_keepalive=protocol == "stateless",
        )

        # This example assumes the Jira MCP server accepts a pre-obtained bearer
        # token. An OAuth-capable transport can be supplied here without changing
        # discovery, model schemas, validation or tool dispatch below.
        jira_headers = (
            {"authorization": f"Bearer {self.jira_token}"}
            if self.jira_token
            else {}
        )
        jira = MCPServerConfig(
            server_id="jira",
            url=self.jira_url,
            client_mode="auto",
            headers=jira_headers,
        )

        # Adding a third server would add another connection configuration. It would
        # not add another schema converter, validator or dispatch implementation.
        return [kubernetes, jira]

    def tool_schemas(self, protocol: Protocol) -> list[dict[str, Any]]:
        """Expose the merged catalog and its owners to the explanatory UI."""

        schemas: list[dict[str, Any]] = []

        # The owner is harness routing state; the remaining metadata is copied from
        # the server-owned ``tools/list`` entry without per-tool transformation.
        for route in self.tool_routes_by_protocol[protocol].values():
            schema = route.tool.public_schema()
            schema["owner"] = route.server_id
            schemas.append(schema)

        return schemas

    async def refresh_tools(self, protocol: Protocol) -> list[dict[str, Any]]:
        """Refresh both server catalogs outside an agent conversation."""

        # The API refresh operation has no run-event stream, so use the same no-op
        # sink as the original harness while preserving normal telemetry logs.
        async def ignore(
            _: str,
            __: str,
            ___: str,
            ____: dict[str, Any] | None = None,
        ) -> None:
            return None

        configs = self.server_configs(protocol)

        # Keep both clients alive until both discovery calls finish. This matters for
        # transports whose client context owns protocol lifecycle resources.
        async with self._clients(configs, protocol, ignore) as (clients, observers):
            await self._discover_all(protocol, clients, ignore)

            # Log one compact record per configured server. The full SDK payload is
            # still available when discovery happens as part of a visible run.
            for config in configs:
                client = clients[config.server_id]
                observer = observers[config.server_id]
                self.telemetry.logger.info(
                    "Harness refreshed one MCP server catalog",
                    extra={
                        "protocol_path": protocol,
                        "mcp_server_id": config.server_id,
                        "endpoint": config.url,
                        "negotiated_version": client.protocol_version,
                        "serving_pod": (
                            observer.serving_pods[-1]
                            if observer.serving_pods
                            else None
                        ),
                    },
                )

        return self.tool_schemas(protocol)

    async def execute(
        self,
        record: RunRecord,
        emit: Emit,
    ) -> tuple[str, int, int, list[str], str]:
        """Execute one ReAct run using the combined Kubernetes + Jira catalog."""

        # Conversation state remains a harness responsibility and uses the model
        # provider's message format. Nothing in this block is an MCP wire message.
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are an operations agent with tools discovered from multiple "
                    "MCP servers. The harness, not you, executes tools. Select only "
                    "from the supplied catalog and base the final answer on tool "
                    "observations. Use one tool per turn."
                ),
            },
            {"role": "user", "content": record.question},
        ]

        # These collections drive the ReAct loop, not MCP. The same observation path
        # accepts results from either Kubernetes or Jira.
        observations: dict[str, dict[str, Any]] = {}
        used_tools: list[str] = []
        self.run_counter.add(
            1,
            {"mcp.protocol.path": record.protocol, "agent.mode": record.mode},
        )

        # Reuse one trace ID across model calls and both MCP server connections so a
        # developer can see the owning server for every selected tool in Jaeger.
        with requested_trace_id(record.trace_id):
            with self.telemetry.tracer.start_as_current_span(
                "agent.run",
                attributes={
                    "agent.name": "multi-mcp-protocol-agent",
                    "agent.orchestration.pattern": "react",
                    "agent.run.id": record.run_id,
                    "agent.mode": record.mode,
                    "mcp.protocol.path": record.protocol,
                    "mcp.server.count": 2,
                    "user.question": record.question,
                },
            ) as root:
                await emit(
                    "run.started",
                    "run",
                    "Multi-MCP harness accepted the run",
                    {
                        "protocol": record.protocol,
                        "mode": record.mode,
                        "mcp_servers": ["kubernetes", "jira"],
                    },
                )

                try:
                    # CONNECT: describe both connections before the official SDK
                    # opens them and performs the appropriate lifecycle operation.
                    configs = self.server_configs(record.protocol)
                    await emit(
                        "mcp.bootstrap.started",
                        "connect",
                        "Harness opened Kubernetes and Jira MCP protocol paths",
                        {
                            "servers": [
                                {
                                    "server_id": config.server_id,
                                    "endpoint": config.url,
                                    "client_mode": config.client_mode,
                                }
                                for config in configs
                            ]
                        },
                    )

                    # AsyncExitStack keeps an arbitrary number of client contexts
                    # open. The ReAct loop can therefore call either owner repeatedly.
                    async with self._clients(
                        configs,
                        record.protocol,
                        emit,
                    ) as (clients, observers):
                        # Preserve existing UI fields by reporting the Kubernetes
                        # comparison path as the run's primary negotiated version.
                        kubernetes_client = clients["kubernetes"]
                        kubernetes_observer = observers["kubernetes"]
                        record.negotiated_version = kubernetes_client.protocol_version

                        # Emit lifecycle evidence separately for each server. Client
                        # entry has already performed initialize or server/discover.
                        for config in configs:
                            client = clients[config.server_id]
                            # Auto mode may negotiate either lifecycle. Inspect the
                            # SDK result instead of guessing from the configured mode.
                            initialize_result = client.session.initialize_result
                            bootstrap_result = (
                                initialize_result
                                if initialize_result is not None
                                else client.session.discover_result
                            )
                            await emit(
                                "mcp.bootstrap.completed",
                                "connect",
                                f"{config.server_id} selected MCP {client.protocol_version}",
                                {
                                    "mcp_server_id": config.server_id,
                                    "negotiated_version": client.protocol_version,
                                    "bootstrap": (
                                        "initialize"
                                        if initialize_result is not None
                                        else "server/discover"
                                    ),
                                    "sdk_result": _model_dump(bootstrap_result),
                                    "session_id_observed": bool(
                                        observers[config.server_id].session_ids
                                    ),
                                },
                            )

                        # DISCOVER + REGISTER: merge tools from both standard
                        # ``tools/list`` responses and remember each owning client.
                        await self._discover_all(record.protocol, clients, emit)

                        # REASON / ACT / OBSERVE: this loop is independent of how
                        # many MCP servers contributed to the effective catalog.
                        for iteration in range(1, 7):
                            record.iterations = iteration
                            with self.telemetry.tracer.start_as_current_span(
                                "react.iteration",
                                attributes={
                                    "react.iteration.index": iteration,
                                    "react.phase": "loop",
                                    "mcp.server.count": len(clients),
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

                                # Inherited _reason reads the merged discovered-tool
                                # registry. It has no Jira or Kubernetes branch.
                                llm_result = await self._reason(
                                    messages,
                                    iteration,
                                    record.mode,
                                    record.protocol,
                                    used_tools,
                                    observations,
                                    emit,
                                )
                                messages.append(llm_result.message)

                                # A response with no tool proposal is the final model
                                # answer; the harness owns this termination decision.
                                if not llm_result.tool_calls:
                                    answer = (
                                        llm_result.message.get("content", "")
                                        or "No final answer returned."
                                    )
                                    await emit(
                                        "react.decision",
                                        "decide",
                                        "Harness stopped the loop",
                                        {
                                            "decision": "stop",
                                            "reason": llm_result.finish_reason,
                                        },
                                    )
                                    root.set_attribute("agent.iterations", iteration)
                                    root.set_attribute(
                                        "agent.tool_call_count",
                                        len(used_tools),
                                    )
                                    return (
                                        answer,
                                        iteration,
                                        len(used_tools),
                                        kubernetes_observer.serving_pods,
                                        kubernetes_client.protocol_version,
                                    )

                                # The model supplies only name + arguments. The route
                                # lookup below selects the owning MCP client privately.
                                call = llm_result.tool_calls[0]
                                result = await self._dispatch_to_owner(
                                    clients,
                                    record.protocol,
                                    call,
                                    emit,
                                )
                                used_tools.append(call.name)
                                observations[call.name] = result

                                # OBSERVE: both Kubernetes and Jira results become the
                                # same provider-format tool message for the next turn.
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

                    # The maximum iteration count remains host policy, not something
                    # determined by either MCP server.
                    raise RuntimeError("agent exceeded max_iterations=6")
                except Exception as exc:
                    # Attach failures from either MCP route to the shared run span.
                    root.record_exception(exc)
                    root.set_status(Status(StatusCode.ERROR, str(exc)))
                    self.telemetry.logger.exception(
                        "Multi-MCP run failed",
                        extra={"run_id": record.run_id},
                    )
                    raise

    @asynccontextmanager
    async def _client_for_server(
        self,
        config: MCPServerConfig,
        protocol: Protocol,
        emit: Emit,
    ) -> AsyncIterator[tuple[Client, MCPWireObserver]]:
        """Open one standard MCP client from data-only connection configuration."""

        # Tag every existing wire event with its owning connection. Reusing the
        # original observer preserves the demo's actual HTTP request/response capture.
        async def tagged_emit(
            event_type: str,
            phase: str,
            title: str,
            details: dict[str, Any] | None = None,
        ) -> None:
            tagged = dict(details or {})
            tagged["mcp_server_id"] = config.server_id
            tagged["mcp_server_url"] = config.url
            await emit(event_type, phase, title, tagged)

        # The UI's legacy/stateless comparison selector describes Kubernetes. Jira
        # uses auto/current negotiation and should not be mislabeled as legacy when
        # the Kubernetes comparison route happens to be legacy.
        observer_protocol: Protocol = (
            protocol if config.server_id == "kubernetes" else "stateless"
        )
        observer = MCPWireObserver(tagged_emit, observer_protocol)

        # Authentication is connection metadata. The harness still does not know
        # how Jira tools translate to Jira REST operations behind the MCP server.
        headers = {
            "user-agent": "multi-mcp-protocol-agent/0.1.0",
            **config.headers,
        }
        async with httpx2.AsyncClient(
            timeout=httpx2.Timeout(30.0, read=120.0),
            follow_redirects=True,
            limits=httpx2.Limits(
                max_connections=20,
                max_keepalive_connections=(
                    0 if config.disable_keepalive else 10
                ),
            ),
            headers=headers,
            event_hooks={
                "request": [observer.on_request],
                "response": [observer.on_response],
            },
        ) as http_client:
            # Streamable HTTP and the official Client own protocol serialization,
            # lifecycle, JSON-RPC IDs and response decoding for both servers.
            transport = streamable_http_client(
                config.url,
                http_client=http_client,
                terminate_on_close=False,
            )
            async with Client(
                transport,
                mode=config.client_mode,
                read_timeout_seconds=120,
                client_info=Implementation(
                    name="multi-mcp-protocol-agent",
                    version="0.1.0",
                ),
            ) as client:
                yield client, observer

    @asynccontextmanager
    async def _clients(
        self,
        configs: list[MCPServerConfig],
        protocol: Protocol,
        emit: Emit,
    ) -> AsyncIterator[
        tuple[dict[str, Client], dict[str, MCPWireObserver]]
    ]:
        """Open every configured client and close all of them as one unit."""

        clients: dict[str, Client] = {}
        observers: dict[str, MCPWireObserver] = {}

        # AsyncExitStack is the scalable part: the lifecycle code does not gain
        # another nested ``async with`` block for every additional MCP server.
        async with AsyncExitStack() as stack:
            for config in configs:
                client, observer = await stack.enter_async_context(
                    self._client_for_server(config, protocol, emit)
                )
                clients[config.server_id] = client
                observers[config.server_id] = observer

            yield clients, observers

    async def _discover_all(
        self,
        protocol: Protocol,
        clients: dict[str, Client],
        emit: Emit,
    ) -> None:
        """Build one effective catalog from both server-owned catalogs."""

        # Replace the old snapshot before refreshing. A production host could build
        # a new local dictionary first and swap atomically after every server succeeds.
        self.tools_by_protocol[protocol] = {}
        self.tool_routes_by_protocol[protocol] = {}

        # The exact same list operation handles Kubernetes and Jira. This loop is the
        # concrete reduction from per-backend adapters to one MCP client interface.
        for server_id, client in clients.items():
            with self.telemetry.tracer.start_as_current_span(
                "mcp.discover.tools",
                attributes={
                    "mcp.method.name": "tools/list",
                    "mcp.server.id": server_id,
                    "mcp.protocol.version": client.protocol_version,
                },
            ):
                result = await client.list_tools(cache_mode="refresh")
                self._store_routed_tools(protocol, server_id, result.tools)
                await emit(
                    "registry.updated",
                    "discover",
                    f"Harness registered {len(result.tools)} tools from {server_id}",
                    {
                        "mcp_server_id": server_id,
                        "tools": [tool.name for tool in result.tools],
                        "sdk_result": _model_dump(result),
                    },
                )

        self.discovered_at[protocol] = time.time()

    def _store_routed_tools(
        self,
        protocol: Protocol,
        server_id: str,
        sdk_tools: list[Tool],
    ) -> None:
        """Register server-owned metadata and remember the execution owner."""

        for sdk_tool in sdk_tools:
            tool = DiscoveredTool.from_sdk(sdk_tool)

            # Tool names are the lookup key exposed to the model. Silently choosing
            # one owner would be unsafe, so require namespacing or policy on collision.
            existing = self.tool_routes_by_protocol[protocol].get(tool.name)
            if existing is not None:
                raise ValueError(
                    f"tool name collision for {tool.name!r}: advertised by "
                    f"{existing.server_id!r} and {server_id!r}"
                )

            # The inherited _reason method receives only DiscoveredTool values and
            # therefore remains unchanged as the number of servers grows.
            self.tools_by_protocol[protocol][tool.name] = tool
            self.tool_routes_by_protocol[protocol][tool.name] = ToolRoute(
                server_id=server_id,
                tool=tool,
            )

    async def _dispatch_to_owner(
        self,
        clients: dict[str, Client],
        protocol: Protocol,
        call: ToolCall,
        emit: Emit,
    ) -> dict[str, Any]:
        """Validate once, resolve the owner, and invoke the generic MCP client."""

        with self.telemetry.tracer.start_as_current_span(
            "tool.dispatch",
            attributes={
                "react.phase": "act",
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": call.name,
                "tool.source": "mcp_discovery",
                "mcp.protocol.path": protocol,
            },
        ) as span:
            # Reject model-invented names before selecting any external connection.
            route = self.tool_routes_by_protocol[protocol].get(call.name)
            if route is None:
                raise ValueError(
                    f"model proposed a tool not present in tools/list: {call.name}"
                )

            # Input validation uses the schema returned by the owning server. There
            # is no separate Jira validator or Kubernetes validator in the harness.
            errors = sorted(
                Draft202012Validator(route.tool.input_schema).iter_errors(
                    call.arguments
                ),
                key=lambda error: list(error.path),
            )
            if errors:
                raise ValueError(
                    "arguments failed the server-owned schema: "
                    f"{errors[0].message}"
                )

            await emit(
                "tool.validated",
                "act",
                "Harness validated the model-proposed arguments",
                {
                    "mcp_server_id": route.server_id,
                    "tool": call.name,
                    "arguments": call.arguments,
                    "schema": route.tool.input_schema,
                },
            )

            # This dictionary lookup is the only execution decision introduced by
            # multiple servers. call_tool remains identical for both backends.
            client = clients[route.server_id]
            span.set_attribute("mcp.server.id", route.server_id)
            result = await client.call_tool(call.name, call.arguments)

            # Reuse the existing content/structuredContent normalization so results
            # from both servers enter the same model observation path.
            payload = _call_result_payload(result)
            self.tool_counter.add(
                1,
                {
                    "mcp.server.id": route.server_id,
                    "mcp.protocol.version": client.protocol_version,
                    "gen_ai.tool.name": call.name,
                },
            )
            await emit(
                "mcp.tool.result",
                "act",
                f"{route.server_id} returned the {call.name} result",
                {
                    "mcp_server_id": route.server_id,
                    "tool": call.name,
                    "arguments": call.arguments,
                    "sdk_result": _model_dump(result),
                    "normalized_result": payload,
                    "is_error": result.is_error,
                },
            )

            # Error recovery remains host policy. This reference keeps the original
            # demo's simple fail-fast behavior for results marked as MCP errors.
            if result.is_error:
                raise RuntimeError(
                    f"MCP tool {call.name} on {route.server_id} returned an error: "
                    f"{payload}"
                )

            return payload
