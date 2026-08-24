# AI Agent Tool Calling Observability Demo

This demo makes an agent harness visible while it calls an internal Python function and a REST API. It runs as long-lived services in the local `kind-mcp-demo` cluster and exports traces, metrics, and logs with the official OpenTelemetry SDK.

The teaching sequence follows:

- [Internal vs Remote Tools](https://truvag3.dev/whitepapers/agent-remote-tools)
- [How AI Agent Frameworks Orchestrate Tool Calls](https://truvag3.dev/whitepapers/agent-orchestration)

MCP is deliberately not part of this first live scenario. A separate Kubernetes Operations MCP lab demonstrates dynamic discovery and reuse without mixing the two teaching goals.

## Live Demo

Prerequisites:

- kubectl context `kind-mcp-demo`
- the existing shared observability services in `travel-demo`
- ingress-nginx mapped to localhost
- Ollama on the host with `gemma4:12b` for real-model mode

Validate the environment:

```bash
PYTHONPATH=src python3 -m tool_calling_demo preflight
PYTHONPATH=src python3 -m tool_calling_demo preflight --live
```

Build and deploy the long-running services:

```bash
docker build -t tool-calling-demo:local .
kind load docker-image tool-calling-demo:local --name mcp-demo
kubectl --context kind-mcp-demo apply -k k8s/base
kubectl --context kind-mcp-demo rollout status deployment/tool-calling-agent -n agent-demo
kubectl --context kind-mcp-demo rollout status deployment/shipping-api -n agent-demo
```

Open these live endpoints:

- Console: <http://tool-calling.localtest.me>
- Kubernetes Operations MCP console: <http://mcp-ops.localtest.me>
- MCP server for Inspector: <http://ops-mcp.localtest.me/mcp>
- Jaeger: <http://jaeger.localtest.me>
- Agent OpenAPI: <http://tool-calling.localtest.me/api/docs>

Start with **Mock** for a deterministic walkthrough. Select **Ollama** to let the locally hosted `gemma4:12b` model choose the same tools. Every run returns a trace ID and a direct Jaeger link.

## What The Console Shows

The event stream separates model intent from application execution:

```text
LLM request with tool schemas
  -> model proposes a tool name and JSON arguments
  -> harness resolves and validates the proposal
  -> harness invokes an internal function or REST adapter
  -> tool result becomes an observation
  -> harness continues or stops the ReAct loop
```

Selecting an event exposes the protocol payload used at that step. LLM request events include the message history, tool schemas, model, and options; LLM response events include the provider response, tool calls, usage, and finish reason. REST request and response events include the URL, method, propagated `traceparent`, JSON bodies, and status.

The tool registry identifies the two boundaries:

- `catalog_lookup`: Python callable in the agent process.
- `shipping_quote`: HTTP adapter calling a separate Kubernetes Deployment.

## Observability

Applications export OTLP/gRPC to `otel-collector.agent-demo.svc.cluster.local:4317`. The Collector sends:

- traces to the existing Jaeger in `travel-demo`;
- metrics to its Prometheus exporter on `:8889`;
- native OTLP logs to the existing Loki.

Important spans in one normal run:

- `agent.run`
- `react.iteration`
- `llm.reason`
- `tool.dispatch`
- `tool.internal catalog_lookup`
- `tool.api shipping_quote`
- `HTTP POST /v1/shipping/quote`
- `POST /v1/shipping/quote` in the shipping service
- `react.observe`
- `react.decide`

Both Pod logs carry the same `trace_id`. Loki stores it as structured metadata. The Collector exposes `agent_runs_total`, `agent_tool_calls_total`, `agent_llm_duration_seconds`, and `shipping_quotes_total`.

## Kubernetes Operations MCP Demo

The second live app runs as `mcp-ops-agent` and `ops-mcp-server` Deployments. The agent uses the official MCP Python SDK's generic Streamable HTTP client to negotiate, discover four server-owned tools, convert their schemas to Ollama tool definitions, and invoke the selected tool. The server uses a namespace-scoped read-only ServiceAccount to call the Kubernetes API.

Open <http://mcp-ops.localtest.me> and start with **Protocol walkthrough**, then repeat with **Ollama**. The selected-event panel exposes actual MCP HTTP request and response bodies captured from the SDK transport.

See [MCP Operations runbook](docs/MCP_OPS_RUNBOOK.md) for the presenter sequence, Inspector setup, RBAC proof, and trace landmarks.

## API

```text
POST /api/runs
GET  /api/runs/{run_id}
GET  /api/runs/{run_id}/events
GET  /api/tools
GET  /api/system
GET  /health/live
GET  /health/ready
```

`POST /api/runs` returns HTTP 202. The events endpoint is replayable Server-Sent Events and accepts `Last-Event-ID`.

## Offline One-Shot Mode

The original file-based workflow remains available for regression checks and offline viewing:

```bash
PYTHONPATH=src python3 -m tool_calling_demo run
PYTHONPATH=src python3 -m tool_calling_demo run --llm ollama --model gemma4:12b
```

It writes artifacts under `telemetry/latest/`, including `trace-viewer.html`. Those files are not the live demo surface.

## Tests And Documentation

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -v
```

- [Implementation steps](docs/IMPLEMENTATION_STEPS.md)
- [Holistic demo plan](docs/HOLISTIC_DEMO_PLAN.md)
- [kind and Jaeger runbook](docs/KIND_JAEGER.md)
- [Testing tutorial](docs/testing-tutorial.html)
- [MCP Operations design](docs/MCP_OPS_DEMO_PLAN.md)
- [MCP Operations runbook](docs/MCP_OPS_RUNBOOK.md)
