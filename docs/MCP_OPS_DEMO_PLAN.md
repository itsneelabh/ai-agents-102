# Kubernetes Operations MCP Demo: Design and Implementation Plan

Status: Implemented and verified in `kind-mcp-demo` on 2026-07-17  
Audience: Software engineers, API developers, architects, and engineering managers  
Runtime: Existing `kind-mcp-demo` cluster, `agent-demo` namespace, and host Ollama `gemma4:12b`  
Presentation surfaces: Live MCP console, Kubernetes, HTTP payloads, and Jaeger

## 1. Purpose

This is a second, independently runnable demonstration. It does not add MCP to the shipping scenario.

The existing Tool Calling Basics demo answers:

> How does an agent harness turn an LLM tool-call proposal into internal Python and REST execution?

The Kubernetes Operations MCP demo answers:

> How can an agent discover and invoke tools supplied by another team without embedding each tool schema and adapter in the harness?

Keeping these demonstrations separate reduces cognitive load. The first demo explains the ReAct loop and execution boundaries. The second starts from the integration duplication exposed by REST adapters and demonstrates what MCP standardizes.

## 2. Learning Outcomes

After the second demo, the audience should be able to explain:

1. MCP does not replace the LLM or the ReAct loop.
2. The agent establishes an MCP connection and negotiates capabilities with `initialize`.
3. The agent discovers model-facing definitions with `tools/list`.
4. The harness converts discovered definitions into Ollama tool schemas at runtime.
5. Ollama proposes a tool call but does not send MCP requests or access Kubernetes.
6. The generic client invokes the selected capability with `tools/call`.
7. The MCP server owns tool names, descriptions, schemas, implementation, and downstream integration.
8. The tool result becomes an observation in the next LLM request.
9. The same MCP server can be used by the custom harness and MCP Inspector.
10. MCP standardizes discovery and invocation; it does not automatically solve authentication, authorization, trust, reliability, or schema quality.

## 3. Scenario

The user asks the agent to inspect the `agent-demo` namespace:

```text
Inspect the agent-demo namespace. List its workloads and summarize Pod health and restarts.
```

This domain is deliberately different from the shipping demo. The audience already understands Kubernetes workloads, HTTP APIs, logs, and distributed tracing, so attention can remain on the MCP interaction.

The read-only MCP server exposes:

| Tool | Downstream boundary | Teaching purpose |
|---|---|---|
| `list_workloads` | Kubernetes Apps API | Discover Deployments and ready/desired replica state |
| `get_pod_status` | Kubernetes Core API | Inspect Pod phase, containers, readiness, and restarts |
| `get_recent_logs` | Kubernetes Pod log API | Retrieve a bounded log tail for one Pod |
| `get_trace_summary` | Jaeger query API | Summarize services and spans for a known trace ID |

All operations are read-only and bounded. The server is restricted to the `agent-demo` namespace by Kubernetes RBAC.

## 4. Architecture

```text
Browser
  -> http://mcp-ops.localtest.me
  -> mcp-ops-agent Deployment
       |-- custom, visible ReAct loop
       |-- Ollama HTTP client -> host.docker.internal:11434
       |-- generic MCP client
       |     initialize
       |     tools/list
       |     tools/call
       v
     ops-mcp-server Service -> ops-mcp-server Deployment
       |-- Kubernetes HTTPS API using ServiceAccount identity
       |-- Jaeger HTTP query API

mcp-ops-agent + ops-mcp-server
  -> OTLP/gRPC -> existing agent-demo Collector
  -> Jaeger, Loki, and Prometheus in travel-demo

MCP Inspector
  -> http://ops-mcp.localtest.me/mcp
  -> the same ops-mcp-server Deployment
```

Long-running workloads:

- `mcp-ops-agent`: serves the live console, run API, SSE events, and generic MCP client.
- `ops-mcp-server`: serves stateless Streamable HTTP MCP at `/mcp`.

Existing shared workloads remain unchanged:

- `otel-collector` in `agent-demo`.
- Jaeger, Loki, Prometheus, and Grafana in `travel-demo`.
- Host Ollama with `gemma4:12b`.

## 5. Ownership Boundary

### Agent owns

- ReAct loop state and termination.
- Generic MCP connection lifecycle.
- Conversion of discovered MCP tools to Ollama tool definitions.
- Generic argument validation and `tools/call` invocation.
- Model requests, observations, event streaming, and telemetry.

### MCP server owns

- Tool names, descriptions, and JSON Schemas.
- Kubernetes and Jaeger integration code.
- Read-only namespace policy and bounded output.
- Tool-specific validation and error handling.
- Server and downstream telemetry.

### Agent must not own

- Hardcoded Kubernetes operations tool schemas.
- A `list_workloads` or `get_pod_status` executor function.
- Kubernetes API credentials or Kubernetes request mapping.
- Jaeger request mapping.

The implementation passes the reuse test when a new server tool appears in the UI and Ollama request after a discovery refresh, without changing agent source code.

## 6. Observable Execution

The live console will expose these event types in order:

```text
run.started
mcp.connect.request
mcp.initialize.response
mcp.wire.request              # actual SDK request; method=tools/list
mcp.tools_list.response
registry.updated
llm.request
llm.response
mcp.wire.request              # actual SDK request; method=tools/call
mcp.tools_call.response
observation.appended
llm.request
llm.response
run.completed
```

Selected-event details show protocol payloads rather than only summaries:

- MCP endpoint and transport.
- Negotiated protocol and server capabilities.
- Complete discovered tool definitions and input schemas.
- Exact model messages and dynamically generated Ollama tool list.
- Selected tool name and arguments.
- MCP call result, including structured content.
- Observation appended to model-visible state.
- Trace ID and span ID for correlation.

The UI must label reconstructed SDK method views as such if the SDK does not expose a raw wire frame. It must not present a fabricated JSON-RPC ID as an exact captured payload.

## 7. Trace Shape

A successful run should have this understandable parent/child structure:

```text
agent.run                                      service: mcp-ops-agent
  mcp.discovery
    MCP initialize                            service: mcp-ops-agent
      POST /mcp                               service: ops-mcp-server
    MCP tools/list                            service: mcp-ops-agent
      POST /mcp                               service: ops-mcp-server
  react.iteration
    llm.reason                                service: mcp-ops-agent
    tool.dispatch
      MCP tools/call get_pod_status           service: mcp-ops-agent
        POST /mcp                             service: ops-mcp-server
          mcp.tool get_pod_status             service: ops-mcp-server
            GET /api/v1/namespaces/.../pods   service: ops-mcp-server
    react.observe
    react.decide
```

Required span attributes include:

- `gen_ai.provider.name=ollama`
- `gen_ai.request.model=gemma4:12b`
- `mcp.transport=streamable_http`
- `mcp.method=initialize|tools/list|tools/call`
- `mcp.tool.name`
- `tool.source=mcp_discovery`
- `server.address`
- `http.request.method`
- `http.response.status_code`
- Kubernetes namespace and resource type, without secrets or service-account tokens.

## 8. MCP Protocol and SDK

- Use the official MCP Python SDK `1.27.2`.
- Keep `<2` in the dependency constraint because SDK v2 is not yet the stable line used by this demo.
- Use protocol revision `2025-11-25` through SDK negotiation.
- Use stateless Streamable HTTP with JSON responses at `/mcp`.
- Use the official `ClientSession` and Streamable HTTP client in the agent.
- Expose the server endpoint for MCP Inspector at `http://ops-mcp.localtest.me/mcp`.
- Label the endpoint `demo.security=local-unauthenticated`.
- Validate any supplied `Origin` against a small local-demo allowlist.

The demo uses the SDK for protocol correctness. It does not implement a partial JSON-RPC server by hand.

## 9. Security Boundaries

This introductory endpoint is unauthenticated and must not be described as production-ready.

Compensating local-demo controls:

- Kubernetes Role permits only `get` and `list` on Deployments, Pods, and Pod logs in `agent-demo`.
- A dedicated `ops-mcp-server` ServiceAccount is used.
- The agent does not receive a Kubernetes API token.
- Tool arguments cannot select another namespace.
- Log output is tail-limited and capped.
- Containers run non-root with a read-only root filesystem.
- Supplied browser Origins are allowlisted.

The advanced Envoy, OPA, Hydra, and OAuth examples already present in the cluster remain the follow-on security discussion.

## 10. User Interface

The second console is visually related to the first but optimized for discovery:

- Query and final answer remain adjacent.
- A connection strip shows agent, MCP server, Collector, Jaeger, and Ollama health.
- The execution timeline adds `Connect` and `Discover` filters before ReAct phases.
- The selected-event panel has enough space for full schemas and payloads.
- A discovered-tools table shows server ownership, schema, and discovery time.
- A direct Jaeger link opens the exact run trace.
- The page links back to the Tool Calling Basics demo, making the intended sequence explicit without combining the workflows.

The console remains a control and protocol-inspection surface. Jaeger remains the authoritative distributed trace viewer.

## 11. API Surface

Agent console/API:

```text
GET  /
GET  /health/live
GET  /health/ready
GET  /api/system
GET  /api/tools
POST /api/discovery/refresh
POST /api/runs
GET  /api/runs/{run_id}
GET  /api/runs/{run_id}/events
```

MCP server:

```text
GET  /health/live
GET  /health/ready
POST /mcp
```

Run creation is asynchronous and the SSE endpoint is replayable, matching the first demo.

## 12. Delivery Steps

1. Add the official MCP SDK dependency pinned to `1.27.2`.
2. Implement the read-only operations server and Kubernetes/Jaeger HTTP clients.
3. Add OpenTelemetry HTTP and tool spans to the server.
4. Implement the generic MCP adapter and runtime discovery registry.
5. Implement mock and real Ollama ReAct execution using only discovered schemas.
6. Add the live API, SSE event stream, and dark console.
7. Add ServiceAccounts, read-only Role/RoleBinding, Deployments, Services, ConfigMap, and ingresses.
8. Build and load the image into `kind-mcp-demo`.
9. Verify discovery, MCP Inspector compatibility, a deterministic run, and a real `gemma4:12b` run.
10. Verify the cross-Pod trace in Jaeger and correlated logs.
11. Add a presenter runbook and exact terminal commands.

## 13. Validation Gates

The implementation is ready for a live rehearsal only when:

- Both new Deployments are long-running and ready.
- The original Tool Calling Basics demo still works unchanged.
- `tools/list` returns all four server-owned definitions.
- The agent `/api/tools` output comes from live discovery.
- No operations schema appears in agent source.
- Mock mode completes without Ollama.
- Ollama mode completes with host `gemma4:12b`.
- The UI shows discovery, model, call, result, and observation payloads.
- One Jaeger trace crosses `mcp-ops-agent` and `ops-mcp-server` with a valid parent chain.
- Kubernetes API calls appear as children of the MCP tool span.
- MCP Inspector can list and invoke the same server.
- An unknown supplied Origin receives HTTP 403.
- The server ServiceAccount cannot mutate Kubernetes resources or read another namespace.

## 14. Presentation Sequence

1. Finish the first demo by showing the schema and REST adapter owned by the harness.
2. Open the separate MCP Operations console.
3. Show the agent source boundary: generic client, no operations schemas.
4. Refresh discovery and inspect `initialize` and `tools/list` payloads.
5. Show that the discovered schemas become the Ollama tool list.
6. Run the namespace inspection question.
7. Select the LLM response to show the proposal, then `tools/call` to show execution.
8. Open Jaeger and follow the request through the agent, MCP server, and Kubernetes API.
9. Open MCP Inspector and invoke one of the same tools without changing the server.
10. Close with the precise claim: MCP standardizes how tools are described, discovered, and invoked across compatible clients; the agent still owns orchestration and operators still own security and reliability.

## 15. Non-Goals

- Replacing `kubectl`, dashboards, or an incident-management platform.
- Granting write access to the Kubernetes cluster.
- Teaching every MCP primitive; resources, prompts, sampling, elicitation, and tasks are outside this demo.
- Presenting unauthenticated MCP as an enterprise deployment pattern.
- Comparing model quality or relying on hidden chain-of-thought.
- Modifying or depending on the unrelated `travel-demo` MCP server.
