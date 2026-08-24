# Agent Tool Calling Demo: Implementation Steps

Status: Execution guide; Tool Calling Basics and MCP Operations vertical slices implemented  
Architecture source: `docs/HOLISTIC_DEMO_PLAN.md`  
Supported environment: Existing `kind-mcp-demo` cluster and `agent-demo` namespace

## 1. Delivery Principles

The implementation proceeds as small vertical increments. Every increment must produce an observable result and pass its validation gate before the next increment starts.

1. Preserve the existing `python -m tool_calling_demo run` workflow until the long-running Tool Calling Basics scenario reaches parity.
2. Keep the introductory scenario independent of MCP. Add MCP only after internal and REST dispatch are demonstrable.
3. Use the official OpenTelemetry SDK for the new live path. Keep the custom file exporter only as a regression fixture and offline fallback.
4. Make application changes in `agent-demo`. Treat changes to shared services in `travel-demo` as separate, reviewed patches.
5. Run a non-mutating preflight before any cluster mutation.
6. Verify each remote span against a real process and Kubernetes workload boundary.

## 2. Implementation Map

| Increment | Deliverable | Primary proof |
|---|---|---|
| 0A | Environment preflight | Actionable pass/fail report without cluster mutation |
| 0B | Regression baseline and architecture records | Existing mock demo and trace-shape tests remain green |
| 1A | Application OpenTelemetry bootstrap | One mock trace, correlated log, and metric reach a local Collector |
| 1B | Collector in `agent-demo` | Trace reaches shared Jaeger through the Collector |
| 1C | Shared metrics and logs integration | Prometheus scrapes `:8889`; Loki accepts native OTLP logs |
| 2A | Long-running agent API | HTTP 202 run creation, status lookup, and replayable SSE |
| 2B | Internal tool path | ReAct loop and in-process function are reconstructable in one trace |
| 2C | Shipping API Deployment | REST client/server spans cross two Pods with propagated context |
| 3A | Live console | Presenter sees execution events and can open the matching Jaeger trace |
| 3B | Failure controls | Validation and remote failures remain visible and correlated |
| 4A | MCP server and generic client | Dynamic discovery and invocation appear as separate service spans |
| 4B | Reuse proof | Kubernetes operations tools are supplied by one server to the harness and MCP Inspector |
| 5 | Automation and tutorials | Repeatable build, deploy, verify, reset, and presentation workflows |

### Current progress

As of 2026-07-17:

- Increment 0A is implemented. Live preflight verifies the Pod-to-host Ollama route, `gemma4:12b`, and a real structured tool call.
- Increments 1A and 1B are implemented with OpenTelemetry Python `1.44.0` and Collector Contrib `0.156.0`.
- Increment 1C is operational for Collector metrics export and native OTLP log ingestion. Loki structured metadata and trace-ID filtering are verified; the shared Prometheus scrape target and Grafana presentation work remain pending.
- Increments 2A through 2C are implemented as long-running `tool-calling-agent` and `shipping-api` Deployments in `agent-demo`.
- Increment 3A is implemented at `http://tool-calling.localtest.me` with replayable SSE, event inspection, tool registry, and a direct Jaeger link.
- Deterministic mock and real `gemma4:12b` runs both complete in three iterations with two tool calls. Their traces contain 18 spans across `tool-calling-agent` and `shipping-api`.
- Increment 3B failure controls have not started.
- Increment 4A is implemented as the separate Kubernetes Operations MCP demo: long-running agent and server Deployments, SDK-based discovery and invocation, dynamic registry, read-only Kubernetes tools, live payload UI, and cross-Pod traces.
- Mock and real `gemma4:12b` MCP runs complete in three iterations with two tool calls. The verified Ollama trace contains 25 spans across `mcp-ops-agent` and `ops-mcp-server`.
- The Inspector-compatible ingress, CORS, allowed-Origin, and rejected-Origin contracts are verified. An interactive MCP Inspector rehearsal remains a presenter preparation step.

## 3. Increment 0A: Non-Mutating Preflight

### Code

- Add `tool_calling_demo.preflight` with structured checks and a machine-readable report.
- Add `python -m tool_calling_demo preflight`.
- Keep cluster checks read-only: context, node readiness, namespaces, Services, Deployments, DNS, and health endpoints.
- Add optional live-model checks for Ollama connectivity, model availability, and tool-call capability.
- Use exit code `0` when all required checks pass and `1` when any required check fails.
- Distinguish `PASS`, `WARN`, `FAIL`, and `SKIP`; warnings must not hide failed prerequisites.

### Commands

```bash
PYTHONPATH=src python3 -m tool_calling_demo preflight
PYTHONPATH=src python3 -m tool_calling_demo preflight --live
PYTHONPATH=src python3 -m tool_calling_demo preflight --json
```

### Validation gate

- Unsupported kubectl context fails before any deployment command is suggested.
- Missing shared Services identify the exact namespace, name, and required ports.
- Offline Ollama does not fail the mock-mode preflight.
- `--live` fails when Ollama, `gemma4:12b`, or tool calling is unavailable.
- Unit tests run without requiring Kubernetes or Ollama.

## 4. Increment 0B: Baseline and Decisions

### Files

- Preserve current trace output under test fixtures rather than regenerating committed `telemetry/latest` files during tests.
- Add architecture records under `docs/adr/` for:
  - custom transparent ReAct harness;
  - official OpenTelemetry SDK and Collector;
  - two-scenario teaching sequence;
  - stable MCP v1 over stateless Streamable HTTP.
- Record the pre-change shared backend configuration needed by Prometheus, Loki, and Grafana.

### Validation gate

- Existing one-shot mock tests pass unchanged.
- Baseline service names, span names, and parent-child relationships are asserted.
- Shared backend snapshots contain no secrets and are documentation or fixtures, not replacement manifests.

## 5. Increment 1A: OpenTelemetry Application Bootstrap

### Python dependencies

- `opentelemetry-api`
- `opentelemetry-sdk`
- OTLP trace, metric, and log exporters
- FastAPI and Uvicorn when the service API is introduced
- framework instrumentation only where it exposes a meaningful boundary

Exact versions must be locked after compatibility tests. Application code imports a small project telemetry bootstrap so exporters and resource attributes are configured consistently.

### Telemetry contract

- Resource attributes include `service.name`, `service.namespace`, `deployment.environment`, Pod name, namespace, and demo scenario.
- OTLP uses gRPC to `otel-collector.agent-demo.svc.cluster.local:4317` in Kubernetes.
- Trace, metric, and log export can be disabled independently for unit tests.
- JSON stdout logs and OTLP logs originate from one logging call.
- Health and metrics endpoints do not produce successful teaching traces.

### Validation gate

- A standalone mock operation emits a trace, metric, and correlated log through an ephemeral test Collector.
- Export failure does not crash request handling, but it is visible in application diagnostics.

## 6. Increment 1B: Collector in `agent-demo`

### Kubernetes resources

Create `k8s/base/collector/` containing:

- Collector ConfigMap;
- ServiceAccount, Role, and RoleBinding for Kubernetes resource enrichment;
- Deployment with liveness/readiness probes and constrained resources;
- ClusterIP Service exposing OTLP/gRPC `4317`, OTLP/HTTP `4318`, health, and Prometheus exporter `8889`.

Collector pipelines:

```text
traces:  OTLP receiver -> memory limiter -> k8s attributes -> batch -> Jaeger OTLP/gRPC
metrics: OTLP receiver -> memory limiter -> k8s attributes -> batch -> Prometheus exporter :8889
logs:    OTLP receiver -> memory limiter -> k8s attributes -> batch -> Loki native OTLP
```

### Validation gate

- Collector configuration validates before deployment.
- Collector becomes ready in `agent-demo`.
- A synthetic or mock application trace appears in shared Jaeger with Pod attributes.
- Collector restarts do not require application restarts.

## 7. Increment 1C: Shared Backend Integration

This increment is isolated because it modifies shared `travel-demo` configuration.

### Prometheus

- Add only the static target `otel-collector.agent-demo.svc.cluster.local:8889`.
- Preserve every existing scrape job and target.
- Confirm the new target is up before proceeding.

### Loki

- Enable `limits_config.allow_structured_metadata: true` if not already enabled.
- Send Collector logs to `http://loki.travel-demo.svc.cluster.local:3100/otlp`; the exporter appends `/v1/logs`.
- Keep trace ID as structured metadata, not a high-cardinality index label.

### Grafana

- Correct trace-to-logs provisioning using the escaped runtime trace variable `$${__trace.traceId}`.
- Preserve existing datasources and dashboards.

### Validation and rollback

- Snapshot each affected ConfigMap before applying an additive patch.
- Run configuration validation before restarting a shared workload.
- Verify existing travel-demo targets and logs after each change.
- Roll back only the specific additive patch if validation fails.

## 8. Increment 2: Tool Calling Basics

### Agent service

Create a long-running FastAPI service with:

```text
POST /api/runs
GET  /api/runs/{run_id}
GET  /api/runs/{run_id}/events
GET  /api/tools
GET  /api/preflight/live
GET  /health/live
GET  /health/ready
```

Run lifecycle:

```text
queued -> running -> completed | failed | cancelled
```

- Generate `run_id` and the root trace ID before queueing.
- Use one bounded worker initially so stage presentation behavior is deterministic.
- Store run state and replay events in memory with a documented TTL.
- Use monotonically increasing SSE IDs and honor `Last-Event-ID`.
- Emit the same normalized event object to SSE, logs, and span events where applicable.

### Harness visibility

The trace must expose:

```text
agent.run
  react.iteration
    llm.reason
    tool.dispatch
      tool.internal catalog_lookup
      or HTTP POST /v1/shipping/quote
    react.observe
    react.decide
```

The UI and trace must distinguish model proposal from harness execution. Tool schemas, proposed arguments, validation result, executor type, observation append, and loop decision must be inspectable with safe payload capture enabled.

### Shipping API

- Move shipping logic into its own FastAPI Deployment and ClusterIP Service.
- Validate request and response schemas.
- Propagate W3C Trace Context over HTTP.
- Return a deterministic response in guided/mock mode.

### Validation gate

- `POST /api/runs` returns HTTP 202 without waiting for completion.
- SSE emits events before the run completes and reconnects without duplicates.
- Repeated requests do not recreate Pods.
- Jaeger shows the internal function in the agent process and REST server work in the shipping API Pod.

## 9. Increment 3: Console and Failure Demonstration

- Serve a compact dark-theme console from the agent service.
- Provide guided, free, and mock modes with guided/mock as the presentation default.
- Show run state, current ReAct phase, tool proposal, validation, execution result, and trace link.
- Add deterministic validation and shipping API failure controls.
- Keep Jaeger as the authoritative trace viewer; the console is a run control and event surface.

Validation requires desktop and mobile layout checks, no overlapping controls, terminal-equivalent commands, and a full normal/failure rehearsal.

## 10. Increment 4: MCP Discovery and Reuse

Detailed architecture and validation criteria are in `docs/MCP_OPS_DEMO_PLAN.md`. This is a separate Kubernetes operations demo, not an MCP variant of the shipping scenario.

- Add the stable official Python SDK with `mcp>=1.27,<2` and lock the exact version.
- Implement protocol version `2025-11-25` at `/mcp` using stateless Streamable HTTP and JSON responses.
- Implement `tools/list` and `tools/call` in a separate Deployment.
- Build one generic MCP client adapter that converts discovered schemas into harness registry entries.
- Do not define MCP capability schemas in the harness.
- Validate supplied `Origin` values against a ConfigMap allowlist and reject unknown origins with HTTP 403.
- Expose the console at `mcp-ops.localtest.me` and the Inspector-compatible endpoint at `ops-mcp.localtest.me/mcp`; retain port-forward instructions as fallback.
- Label the introductory endpoint as local-demo and unauthenticated.

### Validation gate

- A newly exposed server tool appears without changing harness source.
- MCP Inspector can list and invoke the same tools.
- Jaeger shows discovery, invocation, server handling, and downstream business work.
- The server works from both the generic harness and MCP Inspector, while the first demo remains the contrasting capability-specific REST implementation.

## 11. Increment 5: Automation and Presentation Assets

Add commands for:

```text
make preflight
make test
make build
make deploy
make verify
make demo
make reset
```

The final documentation set must include:

- Tool Calling Basics tutorial;
- MCP Discovery and Reuse tutorial;
- live demo runbook with exact narration and expected trace landmarks;
- Ollama, Collector, Jaeger, Loki, Prometheus, and MCP troubleshooting;
- optional persistence and advanced secured-MCP appendices.

## 12. Completion Order

Implementation order is fixed unless a validation gate exposes a design issue:

1. Complete 0A and run it against the local environment.
2. Complete 0B and preserve the old demo.
3. Complete 1A and 1B without modifying shared backends.
4. Review and apply 1C one shared service at a time.
5. Complete the Tool Calling Basics vertical slice through Increment 3.
6. Rehearse and correct the teaching trace before adding MCP.
7. Complete MCP and then final automation and tutorials.

Do not proceed past a failed gate by weakening checks. Record the incompatibility, correct the implementation or baseline, and rerun the gate.
