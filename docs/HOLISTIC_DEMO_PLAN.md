# Agent Tool Calling Education Demo: Holistic Plan

Status: In execution; Tool Calling Basics and Kubernetes Operations MCP implemented on 2026-07-17  
Audience: Software engineers, API developers, architects, and engineering managers  
Primary environment: Existing `kind-mcp-demo` cluster with host-based Ollama `gemma4:12b`  
Primary observability UI: Jaeger

## 1. Executive Summary

The project now provides two independently runnable, live Kubernetes demonstrations built around transparent custom ReAct harnesses.

1. **Tool Calling Basics** explains how an LLM proposes a tool call and how the harness validates, dispatches, executes, observes, and continues the loop. It uses an in-process Python function and a REST API because those boundaries are already familiar to the audience.
2. **Kubernetes Operations MCP** begins with the coupling exposed by the first demo, then uses a separate, familiar operations domain to show how a generic MCP client discovers and invokes server-owned capabilities without capability-specific schemas or adapters in the harness. Its detailed design is in `docs/MCP_OPS_DEMO_PLAN.md`.

The custom ReAct approach remains because it makes orchestration inspectable. The live paths use the official OpenTelemetry Python SDK and an OpenTelemetry Collector. Remote components are real Kubernetes Deployments and Services, so every distributed boundary in Jaeger corresponds to an actual process, Pod, and network hop.

The implementation reuses Jaeger, Prometheus, Loki, Grafana, ingress-nginx, metrics-server, and local-path storage already present in `kind-mcp-demo`. Its application workloads and OpenTelemetry Collector run in `agent-demo`.

The primary proof for every run will be:

```text
live request + Kubernetes execution + correlated logs + one Jaeger trace
```

The generated static HTML viewer can remain as an offline fallback, but it should not be the main presentation surface.

## 2. Implemented Decisions

| Area | Decision | Reason |
|---|---|---|
| Agent orchestration | Keep a small custom Python ReAct harness | The audience can inspect the loop without framework abstractions |
| Demo structure | Split into two scenarios | MCP is introduced only after the integration-reuse problem is visible |
| Runtime | Long-running Kubernetes Deployments | Supports repeated live requests and real service boundaries |
| API layer | FastAPI | Familiar HTTP model, OpenAPI support, simple health endpoints, established OTel instrumentation |
| LLM | Host Ollama with `gemma4:12b` | Meets the local-model requirement and avoids a cloud dependency |
| Telemetry | Official OpenTelemetry Python SDK and OTLP exporters | Demonstrates the tooling the audience would use in production |
| Cluster | Reuse `kind-mcp-demo` | It is healthy, has sufficient capacity, and already hosts the shared platform |
| Application namespace | Reuse the empty `agent-demo` namespace | Keeps new workloads isolated from existing travel and catalog applications |
| Telemetry routing | Add an OpenTelemetry Collector in `agent-demo` | Separates application instrumentation from the shared storage backends |
| Shared backends | Reuse Jaeger, Prometheus, Loki, and Grafana in `travel-demo` | Avoids deploying a third observability stack |
| Cluster platform | Reuse ingress-nginx, metrics-server, and local-path storage | These components are healthy and already available cluster-wide |
| Persistence | Ephemeral by default; optional PVC overlay | Existing observability services have no PVCs and lose data on restart |
| MCP transport | Stateless Streamable HTTP with JSON responses for the Kubernetes demo | Makes the MCP server a real independently deployable network service without adding session complexity |
| MCP implementation | Stable official MCP Python SDK v1 with `mcp>=1.27,<2` and an exact lock | Avoids teaching a partial protocol implementation or depending on the prerelease v2 line |
| Demo control | Small web console plus documented `curl` commands | Supports both visual presentation and API-level inspection |
| Determinism | Guided mode by default, free mode optional | Produces repeatable teaching traces without hiding that the model is guided |
| Run lifecycle | Asynchronous `POST` plus replayable SSE event stream | Shows execution while it happens and avoids long-lived request timeouts |
| Metrics path | OTLP to Collector, Collector Prometheus exporter on `:8889`, existing Prometheus scrape | Preserves the Collector boundary while using Prometheus's pull model |
| Logs path | OTLP to Collector, Collector `otlp_http` exporter to Loki's native `/otlp` endpoint | Keeps logs in the OpenTelemetry pipeline and preserves structured metadata |
| Environment contract | Clean application deployment on the verified `kind-mcp-demo` baseline | Reuses shared services without claiming greenfield-cluster support |
| MCP SDK | Stable Python SDK v1 with `mcp>=1.27,<2`, exact version locked | Avoids the prerelease v2 line and prevents unreviewed breaking upgrades |
| MCP server mode | Stateless Streamable HTTP with JSON responses | Keeps discovery and invocation visible without adding session/SSE complexity |

## 3. Baseline Before Implementation

The initial one-shot prototype proved several important concepts:

- A custom ReAct-style loop calls Ollama and processes structured tool calls.
- The harness supports internal Python, REST, and MCP-shaped tools.
- W3C `traceparent` propagation is implemented across HTTP and MCP metadata.
- One trace contains model, harness, REST, and MCP spans.
- Deterministic mock mode and real Ollama mode both exist.
- Kubernetes manifests can run the scenario as a one-shot Job.
- OTLP-shaped trace data has been accepted by Jaeger.

The prototype also had limitations that mattered for this audience:

- The shipping API and Ollama proxy run as threads in the agent process.
- The MCP server runs as a subprocess in the same Pod.
- Multiple `service.name` values in Jaeger do not currently represent separate Kubernetes workloads.
- The tracer and exporter are custom implementations rather than the official OpenTelemetry SDK.
- Only traces are pushed live; logs and metrics remain local files.
- The Kubernetes Job exits after one predefined question.
- The static HTML viewer does not expose enough attributes, events, payload transitions, or topology.
- MCP `tools/list` is called, but the discovered schema is ignored; the MCP tool remains hardcoded in the harness registry.
- The prompt forces a fixed tool order without clearly labeling the run as guided.

### 3.1 Verified Local Cluster Baseline

The local environment was inspected read-only on 2026-07-16. The active and supported target is `kind-mcp-demo` using the `kind-mcp-demo` kubectl context.

| Capability | Verified state | Planned use |
|---|---|---|
| Kubernetes | Single ready control-plane node, Kubernetes `v1.34.3` | Reuse |
| Capacity | Approximately 1% CPU and 36% memory in use during inventory | Sufficient for planned demo workloads |
| `agent-demo` namespace | Active and empty | Own all new application workloads and the Collector |
| Jaeger `2.14.1` | Healthy; OTLP/gRPC `4317`, OTLP/HTTP `4318`, UI `16686` | Shared trace backend |
| Prometheus `3.9.1` | Healthy; current targets are up | Shared metrics backend after adding the Collector exporter target |
| Loki `3.6.3` | Healthy through Grafana | Shared log backend after ingestion changes |
| Grafana `12.3.1` | Healthy; Jaeger, Prometheus, and Loki datasources provisioned | Supporting metrics and log UI |
| Promtail `3.6.3` | Running but restricted to selected `travel-demo` Pods | Leave unchanged for existing apps; new services send OTLP logs through the Collector |
| ingress-nginx | Healthy and mapped to host ports 80 and 443 | Expose the demo console/API and retain existing Jaeger route |
| metrics-server | Healthy | Cluster resource checks |
| local-path storage | Default storage class available | Optional persistence overlay |
| OpenTelemetry Collector | Not installed | Add in `agent-demo` |
| Operators and CRDs | No OpenTelemetry or Prometheus Operator installed | Use plain Kubernetes manifests and Kustomize |
| Host Ollama | Not listening on `127.0.0.1:11434` during inventory | Required presentation preflight |

Existing host endpoints:

```text
Jaeger:     http://127.0.0.1:13686
Prometheus: http://127.0.0.1:13090
Grafana:    http://127.0.0.1:13000
Ingress:    http://jaeger.localtest.me
```

Two observability stacks currently exist, one in `travel-demo` and one in `content-catalog-demo`. The plan will reuse `travel-demo` because its Jaeger, Prometheus, and Grafana services are already exposed to the host. It will not deploy a third stack.

Known shared-stack limitations:

- Prometheus only discovers `travel-agent` and `mcp-server` in `travel-demo` today.
- Promtail only collects selected `travel-demo` application logs.
- Grafana's provisioned trace-to-logs query currently resolves the trace variable to an empty value and must be corrected.
- Jaeger, Prometheus, and Loki have no PVCs, so their data is lost when their Pods restart.
- Existing MCP services instrument `/health` and `/metrics`, which creates low-value probe and scrape traces in Jaeger.
- Existing MCP Pods logged transient OTLP DNS failures while CoreDNS was starting after a cluster restart. Current Jaeger, Prometheus, Grafana, Loki, and scrape targets are healthy.

The cluster also contains working travel and content-catalog MCP stacks with Envoy, OPA, Hydra, OAuth, metrics, and OpenTelemetry. These are useful as a later advanced security example, but they should not be dependencies of the introductory tool-calling or MCP-discovery scenarios.

### 3.2 Supported Environment Contract

The initial release supports a clean application deployment onto the verified shared-cluster baseline, not creation of a greenfield kind cluster. A preflight command must validate:

- Current context is `kind-mcp-demo`.
- The `mcp-demo-control-plane` node is ready.
- `agent-demo` exists.
- Jaeger, Prometheus, Loki, and Grafana Services exist in `travel-demo` with the expected ports.
- ingress-nginx and CoreDNS are ready.
- Shared backend health endpoints respond.
- Tested backend versions are reported, with a failure for incompatible versions and a warning for untested compatible versions.
- Live mode additionally verifies host Ollama connectivity, `gemma4:12b`, tool capability, and Pod-to-host access.

Application deployment commands must fail before mutation when the baseline contract is not satisfied. A future standalone overlay may bootstrap dedicated backends, but it is outside the initial scope.

## 4. Goals

### 4.1 Teaching Goals

By the end of the presentation, an engineer should be able to explain:

1. The model emits a structured tool-call proposal; it does not execute code.
2. The harness owns tool schemas, validation, dispatch, execution, state, retries, errors, and loop termination.
3. An internal Python tool is an in-process call with no network boundary.
4. A REST tool is an application-specific HTTP integration owned by the harness or an adapter.
5. A tool observation becomes part of the next model request.
6. Trace context follows the execution through each process and network hop.
7. MCP standardizes discovery and invocation but does not replace the ReAct loop.
8. MCP improves reuse by moving tool descriptions and schemas to the server and allowing generic clients.
9. MCP does not automatically solve authentication, authorization, trust, reliability, or business semantics.

### 4.2 Engineering Goals

- Every remote span shown in Jaeger maps to a real Kubernetes service boundary.
- Every run returns its trace ID and a direct Jaeger link.
- The trace exposes each observable harness state transition without claiming access to private model reasoning.
- The same run can be inspected through API output, Pod logs, and Jaeger.
- Mock mode remains deterministic and fully testable without Ollama.
- Ollama mode uses the real local `gemma4:12b` model.
- The two scenarios can be deployed, run, and reset independently.
- Setup and demo commands are reproducible from the verified `kind-mcp-demo` baseline.
- Shared platform changes are additive and do not break the existing travel or content-catalog demos.

## 5. Non-Goals

- Building a production-grade general-purpose agent framework.
- Benchmarking model intelligence or tool-selection quality.
- Exposing or reconstructing hidden chain-of-thought.
- Demonstrating every MCP primitive, transport, or lifecycle feature.
- Replacing existing API gateways, service meshes, or enterprise observability platforms.
- Treating MCP as a replacement for well-designed domain APIs.
- Making the first demo dependent on MCP knowledge.
- Bootstrapping a brand-new kind cluster or rebuilding the shared `travel-demo` observability stack.

## 6. Core Terminology

The presentation and UI should use these terms consistently:

- **LLM tool/function calling:** The provider-specific structured response in which a model proposes a tool name and arguments.
- **Tool execution:** Work performed by the harness after receiving a proposal.
- **Internal tool:** A callable executed inside the harness process.
- **REST tool adapter:** Harness code that maps a tool definition to an application-specific HTTP API.
- **MCP tool:** A capability discovered and invoked through the Model Context Protocol.
- **ReAct loop:** The observable orchestration cycle: model decision, action, observation, and continue/stop decision.
- **Reason phase:** The model request and its observable structured response. It does not mean hidden model reasoning is available.

The existing `llm.reason` span should be renamed to `gen_ai.chat` or `llm.tool_selection`, with `react.phase=reason` retained as an attribute.

## 7. Teaching Narrative

### 7.1 Act One: How Tool Calling Actually Works

Start with concepts the audience already understands: Python functions, HTTP, JSON, APIs, Kubernetes, and distributed traces.

The scenario asks whether a product is available and what it costs to ship it. The agent can use:

- `catalog_lookup`: an in-process Python function.
- `shipping_quote`: a REST API hosted in a separate Kubernetes Deployment.

The audience watches this sequence:

```text
User request
  -> harness builds model request with tool schemas
  -> Ollama returns a structured tool-call proposal
  -> harness parses and validates arguments
  -> harness resolves the tool in its registry
  -> harness executes Python or sends HTTP
  -> harness receives the result
  -> harness appends a tool observation to message state
  -> harness calls Ollama again
  -> Ollama returns another tool call or a final answer
```

The concluding question is: what must an application team implement every time it adds a REST-backed tool?

- Copy or construct the model-facing schema.
- Write a capability-specific adapter.
- Configure endpoint and authentication.
- Map request and response formats.
- Normalize errors and retries.
- Maintain documentation and version compatibility.
- Decide how tool availability is refreshed.

That coupling creates the reason to introduce MCP.

### 7.2 Act Two: Why MCP Exists

Use a separate Kubernetes operations scenario so MCP is learned as a reusable capability protocol, not as a wrapper added to the shipping API. The server exposes bounded, read-only workload, Pod, log, and Jaeger tools that are familiar to this Kubernetes API developer audience.

The MCP scenario shows:

```text
Generic MCP client
  -> initialize
  -> tools/list
  -> convert discovered inputSchema to model tool definition
  -> send discovered tools to Ollama
  -> receive structured tool-call proposal
  -> tools/call
  -> MCP server invokes the Kubernetes or Jaeger HTTP API
  -> result returns to the harness
  -> harness appends the observation
```

The harness must not contain hardcoded Kubernetes operations schemas or capability-specific invocation functions. The generic adapter should be capable of registering any compatible tool returned by `tools/list`.

Reuse must be demonstrated, not asserted. The same MCP server should be invoked from:

- The custom agent harness.
- MCP Inspector.
- Optionally, a minimal second client or test harness.

### 7.3 Optional Act Three: Failure and Operations

After the successful path is understood, demonstrate one controlled failure:

- REST timeout followed by a retry, or
- MCP server unavailable, followed by a surfaced tool error.

The audience should see the same failure in the API response, structured logs, metrics, and Jaeger trace.

## 8. Target Architecture

### 8.1 Shared Platform

```text
Host machine
  Ollama gemma4:12b :11434

kind-mcp-demo cluster
  agent-demo namespace
    agent-basics Deployment + Service
    mcp-ops-agent Deployment + Service
    shipping-api Deployment + Service
    mcp-ops-agent Deployment + Service
    ops-mcp-server Deployment + Service
    OpenTelemetry Collector Deployment + Service
    demo-console (may be served by each agent)

  travel-demo namespace (existing shared backends)
    Jaeger
    Prometheus
    Loki
    Grafana

  cluster platform (existing)
    ingress-nginx
    metrics-server
    local-path storage
```

All new application services export OTLP to the Collector in `agent-demo`. The Collector routes:

- Traces through OTLP/gRPC to `jaeger.travel-demo.svc.cluster.local:4317` with TLS disabled for the local cluster.
- Metrics through the Collector Prometheus exporter at `0.0.0.0:8889`; the existing Prometheus adds one static scrape target for `otel-collector.agent-demo.svc.cluster.local:8889`.
- Logs through the Collector `otlp_http/loki` exporter using base endpoint `http://loki.travel-demo.svc.cluster.local:3100/otlp`; the exporter appends `/v1/logs`.

The Loki configuration now sets `limits_config.allow_structured_metadata: true`, and the Collector-to-Loki OTLP path has been verified with correlated trace and span IDs. Grafana must query the resulting native OpenTelemetry fields and preserve `$${__trace.traceId}` during datasource provisioning. Jaeger remains the primary presentation UI. Metrics and logs support the claim that the run is fully observable but should not distract from the trace-first narrative.

The shared services are intentionally external dependencies from the perspective of `agent-demo`. Their addresses must be configurable so a future clean-cluster overlay can deploy dedicated backends without changing application code.

### 8.2 Tool Calling Basics Topology

```text
curl or demo console
        |
        v
agent-basics Service
        |
        +-- catalog_lookup()
        |     same process
        |
        +-- HTTP POST
              |
              v
        shipping-api Service
              |
              v
        shipping-api Pod

agent-basics and shipping-api
        -> OTLP -> OpenTelemetry Collector -> Jaeger
```

### 8.3 MCP Operations and Reuse Topology

```text
curl or MCP Operations console
        |
        v
mcp-ops-agent Service
        |
        | Streamable HTTP: initialize, tools/list, tools/call
        v
ops-mcp-server Service
        |
        | HTTPS to Kubernetes API / HTTP to Jaeger API
        v
Kubernetes API or Jaeger Service

all services
        -> OTLP -> OpenTelemetry Collector -> Jaeger
```

### 8.4 Ollama Boundary

The agent should call a stable cluster-visible Ollama endpoint configured through `OLLAMA_BASE_URL`. In local kind, that endpoint can resolve to `host.docker.internal:11434` through configuration or a clearly named Kubernetes Service abstraction.

Ollama was not running during the cluster inventory. General Pod readiness must not depend on this optional live provider because mock mode must remain usable when Ollama is offline. `/api/preflight/live` performs the host connectivity, model presence, and tool-capability checks required before a live run. A live run fails fast with a structured preflight error when those checks fail.

The trace must include the agent's client span to Ollama. If an Ollama gateway is retained to create a server-side model boundary, it must run as a separate Deployment and be labeled as a demo gateway. It should not appear as a separate service while running as a thread inside the agent process.

## 9. Component Responsibilities

### 9.1 Agent Harness

- Maintain conversation and tool-observation state.
- Build the model request.
- Normalize Ollama tool-call responses.
- Validate tool arguments against JSON Schema.
- Resolve a tool executor.
- Execute internal, REST, or MCP tools.
- Append observations to model-visible state.
- Enforce maximum iterations and timeout budgets.
- Emit spans, logs, and metrics.
- Return run ID, trace ID, result, and trace URL.

The orchestration logic should remain straightforward Python with no agent framework dependency.

### 9.2 Tool Registry

Each entry should separate definition from execution:

```text
ToolDefinition
  name
  description
  input_schema
  source: static | mcp

ToolExecutor
  type: internal | rest | mcp
  execute(arguments, context)
```

The registry should make these transitions observable:

- Tool registered.
- Tool selected.
- Schema validation passed or failed.
- Executor resolved.
- Execution started and completed.

### 9.3 Shipping API

- Run as a standalone FastAPI Deployment.
- Expose `/v1/shipping/quote`.
- Publish OpenAPI documentation.
- Accept and propagate W3C trace context.
- Support deterministic delay and failure injection in demo mode.
- Emit server spans, structured logs, and request metrics.

### 9.4 MCP Server

- Run as a standalone Deployment using stable MCP Python SDK v1.
- Declare `mcp>=1.27,<2` in project metadata and lock the exact resolved version in the repository.
- Negotiate MCP protocol version `2025-11-25` using the SDK's protocol handling.
- Use stateless Streamable HTTP at `/mcp` with JSON responses; the server does not issue or persist MCP session IDs.
- Publish `list_workloads`, `get_pod_status`, `get_recent_logs`, and `get_trace_summary` through `tools/list`.
- Own the tool description and input schema.
- Execute bounded, read-only calls to the Kubernetes and Jaeger APIs.
- Propagate trace context to downstream HTTP calls.
- Emit discovery and invocation telemetry.
- Validate the `Origin` header against a ConfigMap allowlist. Include the demo ingress origin and the documented MCP Inspector localhost origin; reject any other supplied Origin with HTTP 403.
- Run without application authentication only in this local introductory scenario. Label the endpoint as local-demo/unauthenticated in manifests and documentation; use the existing Envoy/OPA/Hydra stack for the advanced authenticated scenario.
- Expose `ops-mcp.localtest.me/mcp` through ingress-nginx for MCP Inspector, with `kubectl port-forward` documented as the fallback.
- Accept the protocol-required `Accept` and `MCP-Protocol-Version` behavior through the SDK and verify it in contract tests.

### 9.5 OpenTelemetry Collector

- Run in `agent-demo`; do not deploy another Jaeger, Prometheus, Loki, or Grafana instance.
- Receive OTLP/gRPC or OTLP/HTTP from all services.
- Add Kubernetes resource metadata where appropriate.
- Apply batching and memory limits.
- Export traces with `otlp_grpc/jaeger` to `jaeger.travel-demo.svc.cluster.local:4317` using local-cluster insecure transport.
- Expose received OTLP metrics with the `prometheus` exporter on `0.0.0.0:8889` and a ClusterIP Service named `otel-collector`.
- Export logs with `otlp_http/loki` to `http://loki.travel-demo.svc.cluster.local:3100/otlp`.
- Provide a debug exporter that can be enabled for troubleshooting.
- Filter or suppress successful `/health`, `/health/live`, `/health/ready`, and `/metrics` spans before they reach Jaeger.
- Keep backend endpoints configurable rather than hardcoding cross-namespace addresses in application containers.

The minimum Collector pipeline contract is:

```yaml
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
      http:
        endpoint: 0.0.0.0:4318

processors:
  memory_limiter: {}
  k8s_attributes: {}
  batch: {}

exporters:
  otlp_grpc/jaeger:
    endpoint: jaeger.travel-demo.svc.cluster.local:4317
    tls:
      insecure: true
  prometheus:
    endpoint: 0.0.0.0:8889
  otlp_http/loki:
    endpoint: http://loki.travel-demo.svc.cluster.local:3100/otlp

service:
  pipelines:
    traces:
      receivers: [otlp]
      processors: [memory_limiter, k8s_attributes, batch]
      exporters: [otlp_grpc/jaeger]
    metrics:
      receivers: [otlp]
      processors: [memory_limiter, k8s_attributes, batch]
      exporters: [prometheus]
    logs:
      receivers: [otlp]
      processors: [memory_limiter, k8s_attributes, batch]
      exporters: [otlp_http/loki]
```

The final configuration will include explicit memory limits, batching values, probe filtering, health extension, and the RBAC required by `k8s_attributes`.

## 10. Agent API Contract

Each agent Deployment should expose:

```text
POST /api/runs                    # enqueue; returns HTTP 202 immediately
GET  /api/runs/{run_id}           # current status and final result
GET  /api/runs/{run_id}/events    # replayable Server-Sent Events
GET  /api/tools
POST /api/tools/refresh           # MCP scenario
GET  /api/preflight/live          # Ollama/model capability check
GET  /health/live                 # process liveness only
GET  /health/ready                # app configuration and worker readiness
```

`POST /api/runs` generates the run ID and root trace ID before queueing execution. It returns HTTP 202 without waiting for Ollama or tool execution. The agent runs one request at a time by default so logs and presentation output remain readable; additional requests remain `queued`.

Example request:

```json
{
  "question": "Is demo-laptop-13 available and what will it cost to ship to Austin, TX?",
  "mode": "guided",
  "failure": "none",
  "content_capture": true
}
```

Example response:

```json
{
  "run_id": "run_01...",
  "status": "queued",
  "trace_id": "4bf92f3577b34da6a3ce929d0e0e4736",
  "status_url": "/api/runs/run_01...",
  "events_url": "/api/runs/run_01.../events",
  "trace_url": "http://127.0.0.1:13686/trace/4bf92f3577b34da6a3ce929d0e0e4736"
}
```

Run states are:

```text
queued -> running -> completed
                  -> failed
                  -> cancelled
```

`GET /api/runs/{run_id}` returns the current state. Terminal responses include the answer or structured error, iteration count, tools executed, start/end timestamps, trace ID, and trace URL.

The SSE endpoint follows these rules:

- Each event has monotonically increasing `id`, `event`, and JSON `data` fields.
- Events include run ID, trace ID, active span ID, timestamp, phase, iteration, and redacted details.
- Event types include `run.started`, `llm.requested`, `tool.proposed`, `tool.validated`, `tool.started`, `tool.completed`, `observation.appended`, `run.completed`, and `run.failed`.
- The server keeps a bounded per-run replay buffer and honors `Last-Event-ID` so a browser can reconnect without losing the visible sequence.
- The stream closes after a terminal event.
- Run state and event buffers are in memory with a configurable TTL because the initial demo uses one replica. Pod restart behavior is explicit: active runs fail and completed run history is not durable.
- SSE events are derived from the same harness event records used for telemetry. The console must not invent steps that are absent from execution.

The console uses SSE for live progress. The documented terminal workflow uses `curl` to create a run, `curl -N` to follow its event stream, and `GET /api/runs/{run_id}` to retrieve the final result. No long-lived synchronous execution endpoint is required.

## 11. Execution Modes

### 11.1 Guided Mode

- Default presentation mode.
- Uses a system prompt and deterministic model options to produce the intended sequence.
- Clearly labeled in API output, logs, and trace attributes.
- Does not silently claim that the model independently invented the plan.

### 11.2 Free Mode

- Allows the model to select any available tool and order.
- Useful for discussion after the deterministic walkthrough.
- May produce different traces and is not used for acceptance tests.

### 11.3 Mock Mode

- Replaces Ollama with a deterministic model stub.
- Supports unit, integration, and CI tests.
- Produces the same normalized tool-call objects as Ollama mode.

## 12. Trace Design

### 12.1 Trace Rules

- One user run produces one root trace.
- Every ReAct iteration is a child of `agent.run`.
- All process and network boundaries use standard client/server parentage.
- Tool arguments and results are captured only when demo content capture is enabled.
- Standard OpenTelemetry attributes are preferred for HTTP, RPC, server, and GenAI data.
- Demo-specific attributes use a stable `demo.*`, `agent.*`, `react.*`, or `tool.*` namespace.
- Metric labels must not include trace IDs, prompts, tool arguments, or other high-cardinality values.

### 12.2 Tool Calling Basics Trace

```text
agent.run
  react.iteration 1
    gen_ai.chat
      event: tool.call.proposed
    tool.dispatch
      event: tool.schema.validation.passed
      tool.internal catalog_lookup
    react.observe
    react.decide

  react.iteration 2
    gen_ai.chat
      event: tool.call.proposed
    tool.dispatch
      event: tool.schema.validation.passed
      HTTP POST shipping-api/v1/shipping/quote
        POST /v1/shipping/quote
    react.observe
    react.decide

  react.iteration 3
    gen_ai.chat
    react.decide
```

### 12.3 MCP Trace

In presentation mode, MCP discovery can be refreshed as part of the run so the whole lifecycle is visible in one trace. Production-like mode may cache discovery separately.

```text
agent.run
  mcp.initialize
    POST /mcp
  mcp.tools.list
    POST /mcp
    event: tool.registered

  react.iteration 1
    gen_ai.chat
      event: tool.call.proposed
    tool.dispatch
      mcp.tools.call shipping_quote
        POST /mcp
          mcp.server tools/call shipping_quote
            HTTP POST shipping-api/v1/shipping/quote
              POST /v1/shipping/quote
    react.observe
    react.decide
```

### 12.4 Required Span Attributes and Events

| Span or event | Required evidence |
|---|---|
| `agent.run` | Run ID, scenario, mode, model, final status, iteration count, tool count |
| `react.iteration` | Iteration index, message count before and after |
| `gen_ai.chat` | Model, operation, available tool names, finish reason, token usage, latency |
| `tool.call.proposed` | Tool name and arguments when content capture is enabled |
| `tool.dispatch` | Tool name, executor type, schema source, validation status |
| Internal tool | Function/module identity and outcome |
| REST client/server | Method, route, status, peer service, retry count |
| MCP discovery | Protocol operation, server, discovered tool count, schema version or fingerprint |
| MCP invocation | Tool name, transport, session where applicable, result status |
| `react.observe` | Tool name, observation size, state transition, redacted result when enabled |
| `react.decide` | Continue/stop/error and reason controlled by harness state |

## 13. Logs and Metrics

### 13.1 Structured Logs

Every service should emit JSON logs containing:

- Timestamp and severity.
- `service.name`, namespace, Pod, and version.
- `trace_id` and `span_id` when a span is active.
- Run ID and scenario.
- ReAct iteration.
- Tool name and executor type.
- Outcome and error type.

Logs should describe observable actions, not hidden model reasoning.

Each service uses one structured logging call that is handled twice: a JSON stdout handler for `kubectl logs` and an OpenTelemetry logging handler that exports OTLP to the Collector. Both outputs carry the same run, trace, span, iteration, and tool identifiers. OpenTelemetry Python logging dependencies must be pinned with the rest of the SDK because the logs signal has a different maturity level from traces and metrics.

### 13.2 Metrics

Minimum metrics:

- `agent.runs` counter by scenario, mode, and outcome.
- `agent.run.duration` histogram.
- `agent.react.iterations` histogram.
- `gen_ai.client.duration` histogram by model and outcome.
- `gen_ai.tokens` counter by model and token type.
- `tool.calls` counter by tool, executor type, and outcome.
- `tool.call.duration` histogram.
- `tool.validation.errors` counter.
- `mcp.discovery.tools` gauge.
- `mcp.requests` counter by method and outcome.

Trace IDs and run IDs must not be metric labels.

### 13.3 Shared Backend Integration

The existing telemetry backends are reused with narrowly scoped changes:

- Add one Prometheus scrape job targeting `otel-collector.agent-demo.svc.cluster.local:8889`; applications do not need separate Prometheus scrape endpoints for demo metrics.
- Set Loki `limits_config.allow_structured_metadata: true` and send Collector logs to its native OTLP base endpoint at `/otlp`.
- Do not promote `trace_id` to a Loki label; retain it as a structured field to avoid high-cardinality indexing.
- Correct Grafana provisioning so trace-to-logs queries use native OpenTelemetry fields and preserve the runtime `$${__trace.traceId}` variable.
- Validate all three Grafana datasources after configuration changes.
- Keep the existing 1-day Prometheus retention unless the rehearsal schedule requires more.
- Treat backend data as ephemeral in the default overlay.
- Provide an optional persistence overlay using the existing `standard` local-path storage class.

## 14. Content Capture and Safety

The demo needs payload visibility, but the implementation should teach safe defaults.

- Content capture is disabled by default outside local demo mode.
- The UI and API display whether capture is enabled.
- Tool arguments and observations use redaction hooks before being attached to spans or logs.
- Authorization headers, cookies, tokens, and secrets are always excluded.
- Kubernetes Secrets hold credentials; ConfigMaps hold non-sensitive endpoints and demo settings.
- Trace and log retention is documented.
- The presentation explicitly distinguishes observable model input/output from inaccessible internal reasoning.

## 15. Live Demo Console

The console is a control surface, not a replacement trace viewer. It should remain restrained and operational.

Required controls:

- Separate consoles: Tool Calling Basics and Kubernetes Operations MCP.
- Guided/free mode selector.
- Question input.
- Failure injection selector.
- Content-capture toggle with a clear local-demo warning.
- Run command.

Required output:

- Final answer or error.
- Run ID and trace ID.
- Iteration and tool-call counts.
- Chronological execution events.
- Direct Jaeger trace link.
- Equivalent `curl` command.

The execution event list should come from harness events or the run API. It must not synthesize events that are absent from telemetry.

## 16. Kubernetes Design

### 16.1 Workloads

- Replace the primary Job with long-running Deployments.
- Retain a Job as an automated smoke test and trace fixture generator.
- Give each remote component a ClusterIP Service.
- Add readiness and liveness probes.
- Add resource requests and limits appropriate for a local cluster.
- Add `service.version`, scenario, and component labels.
- Keep all new application and Collector workloads in the existing `agent-demo` namespace.
- Treat the `travel-demo` backends as shared dependencies, not as owners of this application.
- Do not modify or reuse the existing travel/content application, MCP, Envoy, OPA, or Hydra Deployments for the introductory scenarios.
- Add ingress routes with demo-specific hostnames instead of changing existing `agent.localtest.me` behavior.
- Exclude the unreachable `kind-perf` context from all runbooks and automation.

### 16.2 Configuration

Use ConfigMaps for:

- Ollama endpoint and model.
- OTLP Collector endpoint.
- Jaeger public base URL.
- Guided/free defaults.
- Content-capture default.
- Failure-injection enablement.
- Shared Jaeger, Prometheus, and Loki endpoints.
- Demo public hostname and Jaeger public URL.
- MCP protocol version, stateless mode, public endpoint, and allowed Origins.
- Run queue depth, event replay limit, and run-state TTL.

Use Secrets for any credentials or tokens introduced later.

### 16.3 Suggested Kustomize Layout

```text
k8s/
  base/
    namespace.yaml
    agent/
    shipping-api/
    otel-collector/
    ingress/

  overlays/
    tool-basics/
    mcp-reuse/
    full-demo/
    persistence/
```

Each overlay should be independently deployable and should set `demo.scenario` resource attributes.

Shared-backend configuration should live in a clearly separated overlay or patch set. This makes changes to `travel-demo` Prometheus, log collection, and Grafana visible during review and prevents application manifests from silently owning another namespace.

The MCP overlay must include:

- An ingress route for `ops-mcp.localtest.me/mcp`.
- An Origin allowlist for the ingress URL and documented MCP Inspector localhost URL.
- A ClusterIP Service that is not exposed through a NodePort. Add a NetworkPolicy only after preflight verifies that the installed CNI enforces it; do not claim NetworkPolicy as a control when enforcement is unavailable.
- A clear `demo.security=local-unauthenticated` label and annotation.

The introductory MCP endpoint must not be presented as production-secure. Authentication and policy enforcement belong to the existing advanced Envoy/OPA/Hydra example.

## 17. Presentation Runbook

### 17.1 Preparation

1. Confirm the active context is `kind-mcp-demo`; fail fast for any other context.
2. Confirm Docker and the `mcp-demo-control-plane` container are running.
3. Confirm existing Jaeger, Prometheus, Loki, Grafana, ingress-nginx, CoreDNS, and metrics-server workloads are ready.
4. Confirm Jaeger at `http://127.0.0.1:13686`, Prometheus at `http://127.0.0.1:13090`, and Grafana at `http://127.0.0.1:13000`.
5. Start Ollama, verify `127.0.0.1:11434`, and confirm `gemma4:12b` has tool capability.
6. Deploy or update only the Collector, shared-backend configuration patches, and selected scenario.
7. Confirm all `agent-demo` Deployments are ready.
8. Run the deterministic mock smoke test, then the live Ollama smoke test.
9. Confirm fresh traces, logs, and metrics appear in the reused backends.
10. Clear or narrow the Jaeger time window before presenting.

### 17.2 Tool Calling Basics Walkthrough

1. Show `kubectl get deploy,pod,svc -n agent-demo`.
2. Show the two model-facing tool schemas from `GET /api/tools`.
3. Start structured logs with `kubectl logs -f`.
4. Submit the request with `curl` or the console and receive HTTP 202 with run, event, and trace URLs.
5. Follow the SSE stream while the request executes and correlate its trace/span IDs with structured Pod logs.
6. Retrieve the terminal run result and open the returned Jaeger link.
7. In Jaeger, follow model proposal, dispatch, Python execution, HTTP client/server, observation, and next model call.
8. Show the small amount of capability-specific REST adapter code.
9. List the coupling that repeats for every new API-backed tool.

### 17.3 Kubernetes Operations MCP Walkthrough

1. Open the separate Kubernetes Operations MCP console and show that its agent starts with a generic MCP adapter using stable SDK v1.
2. Show the stateless `/mcp` endpoint and local-demo Origin policy.
3. Refresh discovery and inspect `initialize` and `tools/list` spans.
4. Show the discovered schema through `GET /api/tools`.
5. Submit the namespace inspection question and follow its SSE execution events.
6. Follow `tools/call` through the MCP server and Kubernetes API in Jaeger.
7. Invoke `ops-mcp.localtest.me/mcp` from MCP Inspector using the documented allowed Origin.
8. Compare ownership and trace structure with the REST version without pretending both demos expose the same domain.
9. State what MCP standardizes and what remains an operational responsibility.

### 17.4 Failure Walkthrough

1. Select REST timeout or MCP unavailable.
2. Run the same request.
3. Show retry or failure in logs.
4. Open the returned trace.
5. Show error status, exception event, duration, and propagated outcome.
6. Confirm the corresponding error metric increased.

## 18. Failure Scenarios

Failure injection must be explicit, deterministic, and disabled by default.

| Scenario | Teaching point | Expected trace evidence |
|---|---|---|
| REST timeout | Harness owns timeout and retry policy | First client span error, retry event, second attempt or final failure |
| REST 500 | Remote service failure is distinct from model behavior | Server error span and propagated tool error |
| Invalid tool arguments | Structured output still requires validation | Validation failure before executor span |
| Unknown tool | Registry controls executable capabilities | Dispatch error without arbitrary execution |
| MCP unavailable | Discovery/invocation is a remote dependency | MCP client error and no server span |
| MCP schema change | Discovery reduces hardcoding but requires compatibility handling | New schema fingerprint and validation result |
| Ollama timeout | Model boundary has its own reliability budget | `gen_ai.chat` error and run termination |
| Max iterations | Harness, not model, enforces loop limits | Root error with final iteration count |

## 19. Testing Strategy

### 19.1 Unit Tests

- Ollama response normalization.
- Tool schema validation.
- Registry resolution.
- ReAct state transitions.
- Continue/stop/max-iteration decisions.
- Trace-context formatting and extraction.
- Content redaction.
- MCP schema-to-tool-definition conversion.

### 19.2 Component Tests

- Shipping API request, validation, delay, and failure modes.
- MCP initialize, tools/list, tools/call, and error responses.
- Agent API request and response contracts.
- Run state transitions, bounded queue behavior, SSE event ordering, replay through `Last-Event-ID`, and terminal stream closure.
- Mock model guided sequence.
- Live preflight behavior when Ollama is available, unavailable, or missing the requested model.
- MCP Origin allowlist, protocol version, stateless behavior, JSON responses, and unsupported-header errors.

### 19.3 Integration Tests

- Internal and REST tools produce one correlated trace.
- MCP discovery dynamically registers the tool.
- MCP invocation and downstream REST call remain in one trace.
- Tool observations appear in the next model request.
- Failed calls produce error status and correlated logs.
- OTLP traces, metrics, and logs reach the Collector.
- Prometheus scrapes Collector-exported metrics on `:8889`.
- Collector exports native OTLP logs to Loki `/otlp/v1/logs` with structured metadata enabled.
- The asynchronous API, SSE records, structured logs, and Jaeger spans agree on run, trace, span, iteration, and tool-call identifiers.

### 19.4 kind End-to-End Tests

- Assert the active context is `kind-mcp-demo` before making changes.
- Verify the shared backend versions, health endpoints, and service DNS names.
- Build and load all images.
- Deploy each overlay.
- Wait for rollout readiness.
- Run the mock scenario and assert trace shape through the Jaeger API.
- Run an optional live Ollama smoke test.
- Assert each server span reports the expected Kubernetes Pod and namespace.
- Assert the API returns a usable Jaeger link.
- Assert Prometheus keeps its existing targets, reports the Collector `:8889` target healthy, and exposes metrics for every intended `agent-demo` service.
- Assert structured logs are queryable in Loki and link back to the matching Jaeger trace.
- Assert the Collector is the only application telemetry ingress and that Prometheus scrapes its exporter target.
- Assert health and metrics endpoints do not create successful application traces in Jaeger.
- Restart an application Pod and confirm the long-running Deployment recovers.
- Treat shared backend restart persistence as an optional-overlay test, not a default requirement.

### 19.5 Presentation Acceptance Test

A rehearsal succeeds only when a presenter can start from a `curl` request and, without opening source code, prove from Kubernetes, logs, and Jaeger:

- Which tools were available.
- Which tool the model proposed.
- Which executor the harness selected.
- Where the code ran.
- What network calls occurred.
- What observation was appended.
- Why the harness continued or stopped.

## 20. Repository Structure

Proposed structure:

```text
src/
  agent_harness/
    api.py
    orchestration.py
    model_clients/
    tool_registry.py
    executors/
    telemetry.py

  shipping_api/
    app.py
    domain.py

  shipping_mcp/
    server.py

  demo_common/
    settings.py
    logging.py
    telemetry.py

tests/
  unit/
  component/
  integration/
  e2e/

k8s/
  base/
  overlays/

docs/
  HOLISTIC_DEMO_PLAN.md
  TOOL_CALLING_TUTORIAL.md
  MCP_REUSE_TUTORIAL.md
  LIVE_DEMO_RUNBOOK.md
```

The existing implementation should remain runnable until the new Tool Calling Basics scenario reaches parity.

## 21. Delivery Phases

### Phase 0: Baseline and Guardrails

- Preserve the current deterministic trace as a regression fixture.
- Document current behavior and known limitations.
- Record the verified `kind-mcp-demo` inventory and shared service endpoints.
- Snapshot the current `travel-demo` Prometheus, Promtail, Grafana, and ingress configuration before creating additive patches.
- Establish version control before broad restructuring if the directory remains outside a Git repository.
- Add architecture decision records for the custom harness, OpenTelemetry, MCP transport, and scenario split.
- Implement a non-mutating shared-cluster preflight command.

Exit criteria:

- Current tests pass.
- Baseline trace shape is recorded.
- Shared backend health checks pass and current scrape targets are recorded.
- Unsupported contexts or missing shared dependencies fail before deployment.
- Proposed decisions in this document are accepted or revised.

### Phase 1: Official Observability Foundation

- Add OpenTelemetry API, SDK, instrumentation, and OTLP exporters.
- Deploy an OpenTelemetry Collector in `agent-demo`.
- Export traces to the existing `travel-demo` Jaeger.
- Add correlated structured logs and baseline metrics.
- Expose Collector metrics on `:8889` and add one static target to the existing Prometheus without replacing existing jobs.
- Enable Loki structured metadata, export logs through native OTLP at `/otlp`, and correct Grafana trace-to-logs correlation.
- Filter successful probe and scrape spans.
- Add optional persistence patches using the existing local-path storage class.
- Preserve current pedagogical span names where they remain accurate.

Exit criteria:

- A mock run appears in Jaeger through the Collector.
- Logs contain matching trace and span IDs.
- Baseline metrics are queryable.
- Prometheus reports the Collector exporter target as healthy.
- Loki accepts native OTLP logs and preserves trace ID as structured metadata rather than an index label.
- Existing travel-demo metrics and logs remain available.
- Grafana can navigate from a trace to matching structured logs.
- Successful health probes and Prometheus scrapes do not clutter the demo service traces.
- Custom OTLP serialization is no longer the live path.

### Phase 2: Tool Calling Basics Services

- Convert the agent to a long-running FastAPI Deployment.
- Move the shipping API into its own Deployment and Service.
- Keep `catalog_lookup` in process.
- Add schema validation and observable registry dispatch.
- Implement the queued run state machine, bounded single-worker execution, replayable SSE events, and run TTL.
- Return status, event, and trace links from the run API.

Exit criteria:

- Repeated requests work without recreating Pods.
- API requests return HTTP 202 immediately and live events arrive before execution completes.
- SSE reconnection with `Last-Event-ID` replays missed events without duplication.
- Jaeger resource data proves the REST server span came from the shipping API Pod.
- The full tool-call and observation loop is reconstructable from one trace.

### Phase 3: Live Console and Failure Controls

- Build the small run console.
- Add guided/free/mock mode controls.
- Add deterministic failure injection.
- Add direct Jaeger links and equivalent `curl` commands.

Exit criteria:

- A presenter can run the scenario from either UI or `curl`.
- Normal and failure traces are easy to distinguish.
- The console does not duplicate or replace Jaeger.

### Phase 4: MCP Discovery and Reuse

- Pin stable MCP Python SDK v1 with `mcp>=1.27,<2` and commit the exact dependency lock.
- Implement a stateless Streamable HTTP server with JSON responses at `/mcp` and protocol version `2025-11-25`.
- Implement a generic MCP client adapter.
- Dynamically register `tools/list` results.
- Remove hardcoded MCP tool schemas from the harness.
- Add dedicated ingress, Origin validation, and explicit local-unauthenticated labeling.
- Add MCP Inspector instructions.

Exit criteria:

- The harness discovers and invokes a tool it does not define locally.
- Discovery and invocation are visible in Jaeger.
- MCP Inspector invokes the same server successfully.
- Unknown Origins are rejected, allowed Origins work, and no MCP session state is created.
- The first demo's capability-specific REST ownership can be compared with the second demo's dynamically discovered operations tools.

### Phase 5: End-to-End Automation and Tutorials

- Add kind end-to-end tests.
- Add one-command build, deploy, verify, and reset workflows.
- Rewrite the testing tutorial around the two scenarios.
- Create a concise live presentation runbook.
- Add troubleshooting for Ollama, Collector, Jaeger, and MCP.
- Document the shared-backend dependency and the optional persistence overlay.
- Document the existing secured MCP stacks as an optional advanced follow-on, not a prerequisite.

Exit criteria:

- A clean application deployment succeeds on a baseline-compliant `kind-mcp-demo` cluster.
- Preflight produces actionable failures when shared dependencies or Ollama are unavailable.
- All automated trace-shape assertions pass.
- The presenter can complete both scenarios and one failure scenario reliably.

## 22. Definition of Done

The project is ready for the intended audience when all of the following are true:

- Tool Calling Basics and Kubernetes Operations MCP run independently.
- The primary workloads are long-running Deployments.
- Remote boundaries in Jaeger correspond to separate Pods and Services.
- The official OpenTelemetry SDK exports through the Collector.
- The Collector exposes metrics for Prometheus on `:8889` and exports logs to Loki's native OTLP endpoint.
- The Collector and all new application workloads run in `agent-demo`.
- Jaeger, Prometheus, Loki, and Grafana are reused from `travel-demo`; no third observability stack is deployed.
- Traces, correlated logs, and metrics are available live.
- Every run returns a trace ID and direct Jaeger link.
- Every run returns immediately with status and SSE URLs, and the console shows authoritative execution events before completion.
- The trace exposes tool definitions, model proposals, validation, dispatch, execution, observation, and loop decisions.
- MCP discovery dynamically controls the model-facing tool registry.
- The same MCP server works with the harness and MCP Inspector.
- MCP uses the locked stable v1 SDK, stateless Streamable HTTP, protocol `2025-11-25`, JSON responses, and an enforced local Origin allowlist.
- Guided mode is clearly identified.
- No presentation claims access to hidden model reasoning.
- At least one controlled failure can be demonstrated end to end.
- Mock tests are deterministic and live Ollama smoke tests use `gemma4:12b`.
- Successful health and metrics traffic is excluded from the teaching traces.
- The default overlay documents ephemeral telemetry, and an optional persistence overlay is available if approved.
- Setup, rehearsal, presentation, and cleanup are documented.

## 23. Risks and Mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Local model chooses an unexpected tool | Demo flow becomes inconsistent | Guided mode, temperature zero, mock fallback, free mode only after core walkthrough |
| Ollama is slow after model unload | Long silent pause | Warm-up request and visible model-call duration |
| Ollama is stopped or unreachable from kind | Live scenario cannot start | Preflight host port, model availability, and Pod-to-host connectivity; keep mock mode available |
| Too many observability components distract the audience | Core harness lesson is diluted | Lead with Jaeger; keep metrics and logs supporting rather than primary |
| Payload capture leaks sensitive data | Unsafe practice is taught | Explicit local-demo toggle, redaction, safe defaults |
| MCP appears to replace REST | Architecture lesson becomes inaccurate | Use MCP as an agent-facing layer that may call the same REST backend |
| Jaeger service names imply false boundaries | Audience forms an incorrect topology | Separate Deployments and verify Pod resource attributes |
| Instrumentation creates an unreadable trace | Important phases are buried | Define and test a stable trace contract; suppress low-value spans |
| Shared backends are changed by another demo | Rehearsal becomes fragile | Health preflight, version checks, additive configuration, and recorded baseline |
| Shared backend configuration breaks existing demos | Travel/content scenarios regress | Separate reviewed patches and end-to-end checks for existing scrape targets and datasources |
| Shared-cluster prerequisites drift | Deployment fails or telemetry silently disappears | Non-mutating context, version, service, DNS, and health preflight before every deploy |
| SSE client disconnects during a run | Live console appears to miss execution steps | Bounded replay buffer, monotonically increasing event IDs, and `Last-Event-ID` support |
| MCP prerelease introduces breaking changes | Client/server behavior changes during implementation | Stable v1 constraint, exact dependency lock, and protocol contract tests |
| Introductory MCP endpoint is mistaken for production-secure | Audience copies an unsafe deployment pattern | Origin validation, local-only ingress, explicit unauthenticated labeling, and advanced auth follow-on |
| Telemetry disappears after a Pod restart | Rehearsal evidence is lost | Document ephemeral default, avoid restarts during the talk, and provide optional PVC overlay |
| Probe and scrape traces clutter Jaeger | Teaching trace is hard to find | Exclude successful health and metrics endpoints from instrumentation or Collector export |
| Grafana trace-to-logs variable is expanded incorrectly | Correlation link returns no logs | Escape the runtime variable in provisioning and add a datasource correlation test |
| SDK or protocol changes | Instructions drift | Pin dependencies, record protocol version, and test MCP contracts |

## 24. Review Checklist

The following decisions should be confirmed before implementation begins:

- [ ] Approve two scenarios instead of one combined trace.
- [ ] Approve the same shipping capability for REST-to-MCP comparison.
- [ ] Approve the custom harness plus FastAPI service layer.
- [ ] Approve replacing custom telemetry with the official OpenTelemetry SDK.
- [x] Use asynchronous HTTP 202 run creation with replayable SSE execution events.
- [x] Route metrics through the Collector Prometheus exporter on `:8889` and scrape it from existing Prometheus.
- [x] Route logs through Collector `otlp_http` to Loki's native `/otlp` endpoint and enable structured metadata.
- [x] Use the verified `kind-mcp-demo` baseline instead of claiming clean-cluster bootstrap support.
- [x] Pin stable MCP Python SDK v1, use stateless Streamable HTTP JSON responses, and enforce an Origin allowlist.
- [x] Use `kind-mcp-demo` as the only supported local demo cluster for the initial release.
- [ ] Approve `agent-demo` as the owner of all new application and Collector workloads.
- [ ] Approve deploying an OpenTelemetry Collector in `agent-demo`.
- [ ] Approve reusing Jaeger, Prometheus, Loki, and Grafana from `travel-demo` instead of deploying another stack.
- [ ] Approve additive shared-backend patches for the Collector scrape target, Loki structured metadata, and Grafana trace-to-logs correlation.
- [ ] Decide whether the default demo remains ephemeral or enables the optional PVC overlay.
- [ ] Approve a small live console as a control surface.
- [ ] Confirm the default failure scenario for the presentation.
- [ ] Confirm whether the Ollama gateway should remain as a real Deployment or be removed in favor of a direct client span.
- [ ] Confirm whether the existing Envoy/OPA/Hydra MCP stacks should appear as an optional advanced section.

## 25. References

- [Internal vs Remote Tools](https://truvag3.dev/whitepapers/agent-remote-tools)
- [How AI Agent Frameworks Orchestrate Tool Calls](https://truvag3.dev/whitepapers/agent-orchestration)
- [OpenTelemetry Python](https://opentelemetry.io/docs/languages/python/)
- [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/)
- [OpenTelemetry and Prometheus](https://opentelemetry.io/docs/compatibility/prometheus/)
- [Loki native OpenTelemetry ingestion](https://grafana.com/docs/loki/latest/send-data/otel/)
- [MCP Transports](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)
- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [Kubernetes Workload Management](https://kubernetes.io/docs/concepts/workloads/controllers/)
- [Kubernetes Jobs](https://kubernetes.io/docs/concepts/workloads/controllers/job/)
