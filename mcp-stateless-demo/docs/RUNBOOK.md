# Stateless MCP Demo Runbook

This runbook creates a disposable `kind` cluster, installs the small observability stack required by the protocol demo, and deploys the workloads in `mcp-stateless-demo`. It does not require the other tool-calling demos in this repository.

## 1. Components

| Component | Location | Required | Purpose |
|---|---|---:|---|
| Docker, kind, kubectl | Host | Yes | Build images and run the local Kubernetes cluster |
| Ollama with `gemma4:12b` | Host | Yes for Ollama mode | Real local model; Walkthrough mode remains deterministic |
| ingress-nginx | `ingress-nginx` | Yes for the documented URLs | Routes the `*.localtest.me` hosts to Services |
| Jaeger all-in-one | `travel-demo` | Yes for trace viewing | Receives OTLP traces and serves the Jaeger query API/UI |
| OpenTelemetry Collector | `agent-demo` | Yes | Receives application OTLP, forwards traces to Jaeger, and exposes metrics |
| Protocol agent | `mcp-stateless-demo` | Yes | Browser UI, ReAct harness, MCP client, Ollama client, and wire capture |
| Legacy MCP server | `mcp-stateless-demo` | Yes | One-replica `2025-11-25` handshake/session comparison path |
| Stateless MCP server | `mcp-stateless-demo` | Yes | Three-replica `2026-07-28` sessionless comparison path |
| Kubernetes API and read-only RBAC | Cluster / `mcp-stateless-demo` | Yes | Back the two live operations tools |

Loki, Grafana, and a Prometheus server are optional. The demo-local Collector sends logs to its debug exporter and exposes Prometheus-format metrics without requiring those backends.

## 2. Host Prerequisites

Run all commands from the repository root:

```bash
cd ai-agents-102
```

Required commands:

- Docker
- kind
- kubectl
- Ollama

Verify them and install the model if needed:

```bash
docker version
kind version
kubectl version --client
ollama list
ollama pull gemma4:12b
curl -s http://127.0.0.1:11434/api/tags
```

The Kubernetes Pods reach host Ollama at `host.docker.internal:11434`, which is supported by Docker Desktop and OrbStack on macOS.

## 3. Create The Cluster And Shared Runtime

Create the cluster with localhost ports 80 and 443 mapped into the control-plane node:

```bash
kind create cluster \
  --name mcp-demo \
  --config mcp-stateless-demo/kind-config.yaml
```

The checked-in Ingress objects use `ingressClassName: nginx`. Install the pinned ingress-nginx kind manifest and wait for it:

```bash
kubectl --context kind-mcp-demo apply -f \
  https://raw.githubusercontent.com/kubernetes/ingress-nginx/controller-v1.15.1/deploy/static/provider/kind/deploy.yaml

kubectl --context kind-mcp-demo rollout status \
  deployment/ingress-nginx-controller \
  -n ingress-nginx --timeout=180s
```

Ingress NGINX is retired and no longer receives security fixes. Its retained artifacts are acceptable for this disposable localhost-only demo, but should not be copied into a production design. If it is deliberately omitted, the agent UI itself remains reachable with the `kubectl port-forward` command in Troubleshooting, although the documented hostnames and direct Jaeger links will not work without additional URL overrides.

Deploy the demo-local Jaeger and Collector resources:

```bash
kubectl --context kind-mcp-demo apply -k \
  mcp-stateless-demo/k8s-observability

kubectl --context kind-mcp-demo rollout status \
  deployment/jaeger -n travel-demo --timeout=240s
kubectl --context kind-mcp-demo rollout status \
  deployment/otel-collector -n agent-demo --timeout=240s
```

Jaeger uses transient in-memory storage. Traces disappear when its Pod is replaced.

## 4. Build the Three Images

Each image has an independent, fully constrained dependency set and a digest-pinned Python base image. The legacy SDK and stable v2 SDK are never installed in the existing demo images.

```bash
docker build \
  -f mcp-stateless-demo/server-v1/Dockerfile \
  -t mcp-legacy-server:local \
  mcp-stateless-demo

docker build \
  -f mcp-stateless-demo/server-v2/Dockerfile \
  -t mcp-stateless-server:local \
  mcp-stateless-demo

docker build \
  -f mcp-stateless-demo/agent-v2/Dockerfile \
  -t mcp-protocol-agent:local \
  mcp-stateless-demo
```

Load the images into the existing kind cluster:

```bash
kind load docker-image mcp-legacy-server:local --name mcp-demo
kind load docker-image mcp-stateless-server:local --name mcp-demo
kind load docker-image mcp-protocol-agent:local --name mcp-demo
```

## 5. Deploy the Isolated Namespace

```bash
kubectl apply -k mcp-stateless-demo/k8s

# Required on both first deployment and redeployment. The demo deliberately
# uses local image tags, so applying unchanged manifests does not replace Pods.
kubectl rollout restart deployment -n mcp-stateless-demo

kubectl rollout status deployment/ops-mcp-legacy \
  -n mcp-stateless-demo --timeout=120s
kubectl rollout status deployment/ops-mcp-stateless \
  -n mcp-stateless-demo --timeout=120s
kubectl rollout status deployment/mcp-protocol-agent \
  -n mcp-stateless-demo --timeout=120s

kubectl get pods -n mcp-stateless-demo -o wide
```

Expected topology:

```text
mcp-protocol-agent   1 Running Pod
ops-mcp-legacy       1 Running Pod
ops-mcp-stateless    3 Running Pods
```

Open the live UI:

```text
http://mcp-scale.localtest.me
```

The direct MCP endpoints are available for HTTP inspection at:

```text
http://mcp-legacy.localtest.me/mcp
http://mcp-stateless.localtest.me/mcp
```

## 6. Verify Dependencies From the Agent Pod

The status strip in the UI should show five green indicators. The same check is available as JSON:

```bash
curl -s http://mcp-scale.localtest.me/api/system | jq
```

Expected checks:

```json
{
  "legacy": "up",
  "stateless": "up",
  "collector": "up",
  "jaeger": "up",
  "ollama": "up"
}
```

This validates that a long-running agent Pod can reach the host Ollama process through `host.docker.internal:11434`.

## 7. Rehearse With the Deterministic Driver

Use the deterministic `Walkthrough` mode first. It uses the live MCP servers, tools, Kubernetes API, and OpenTelemetry pipeline; only the model decision is deterministic.

1. Select **2025 Handshake** and **Walkthrough**.
2. Keep the default operations question and click **Run comparison path**.
3. Confirm the timeline contains `initialize`, `notifications/initialized`, `tools/list`, two `tools/call` requests, and three ReAct iterations.
4. Select `mcp.initialize.response` and show the `mcp-session-id` response header.
5. Select a later `mcp.tools_call.request` and show the same session ID being sent back.
6. Confirm **Serving Pods** shows the one legacy Pod.
7. Select **2026 Stateless** and run the same question.
8. Confirm `server/discover` replaces the initialize handshake and no event contains `mcp-session-id`.
9. Select a `mcp.tools_call.request` and show `mcp-protocol-version`, `mcp-method`, `mcp-name`, the JSON-RPC body, and `_meta` trace context.
10. Confirm **Serving Pods** reports multiple stateless Pods when the Service distributes the fresh demo connections.

The stateless client intentionally opens a fresh HTTP connection for each request to make replica selection visible. This is a presentation mechanism. The protocol removes session affinity; Kubernetes does not guarantee that every request selects a different Pod.

## 8. Show the ReAct Loop

Use the phase filters to keep the explanation focused:

1. **Reason**: open `llm.request` to show the user messages and JSON Schemas returned by live `tools/list`.
2. **Reason**: open `llm.response` to show that the model proposes a tool name and arguments; it does not execute the tool.
3. **Invoke**: show schema validation, the actual MCP request, serving Pod, and response.
4. **Observe**: show the normalized tool output appended to model-visible state.
5. **Decide**: show the harness continue or stop decision.

The important ownership boundary is visible in the payloads: the server owns the tool schema and implementation, the model proposes a call, and the harness validates and dispatches it.

## 9. Show the Distributed Trace

After a completed run, click **Open in Jaeger**. The trace link uses the exact trace ID displayed in the run inspector.

For the stateless path, expect both services:

```text
mcp-protocol-agent
ops-mcp-stateless
```

For the legacy path, expect:

```text
mcp-protocol-agent
ops-mcp-legacy
```

Expand the span tree in this order:

```text
agent.run
  mcp.bootstrap
    MCP send server/discover | MCP send initialize
      MCP HTTP server/discover | MCP HTTP initialize
  react.iteration
    llm.reason
    tool.dispatch
      MCP send tools/call <tool-name>
        MCP HTTP tools/call
          mcp.tool <tool-name>
            HTTP GET kubernetes deployments | pods
```

Use the Pod tags on the server spans to connect the protocol events in the UI to concrete Kubernetes replicas.

## 10. Run With Ollama

Select **Ollama / gemma4:12b** and the stateless path, then run the default question. This is slower than the deterministic walkthrough because the model reasons on the host.

The timeline should show:

- full `/api/chat` request payload, including discovered MCP tool schemas
- model response and proposed tool call
- actual MCP request and result
- observation added to the next LLM request
- model-produced final answer

If this run fails, check:

```bash
ollama list
curl -s http://127.0.0.1:11434/api/tags | jq
kubectl logs -n mcp-stateless-demo deployment/mcp-protocol-agent --tail=200
```

## 11. Optional Pod-Replacement Proof

This proof is isolated to the three-replica stateless deployment.

1. Start a stateless Ollama run.
2. Wait until `server/discover.response` and `tools_list.response` are visible and the first `llm.request` is in progress.
3. Read the serving Pod from the selected discovery event.
4. In a terminal, delete only that stateless server Pod:

```bash
kubectl delete pod -n mcp-stateless-demo <serving-pod-name>
kubectl get pods -n mcp-stateless-demo -w
```

5. Return to the UI. The subsequent self-contained `tools/call` should complete through an available replica, while the Deployment creates a replacement Pod.

This demonstrates the precise claim: no protocol session requires the tool call to return to the Pod that handled discovery.

## 12. Troubleshooting

Inspect only the new namespace:

```bash
kubectl get all,ingress -n mcp-stateless-demo
kubectl describe pod -n mcp-stateless-demo <pod-name>
kubectl logs -n mcp-stateless-demo deployment/mcp-protocol-agent --tail=200
kubectl logs -n mcp-stateless-demo deployment/ops-mcp-legacy --tail=200
kubectl logs -n mcp-stateless-demo deployment/ops-mcp-stateless --tail=200
```

All three services write one readable line per record on stdout. The JSON-RPC verb has its own
column, with the arrow pointing toward the MCP server on both sides of the wire:

```
19:40:49 INFO  legacy             → initialize       MCP request received     id=1 version=2025-11-25 session=no
19:40:49 INFO  legacy             ← initialize       MCP response sent        id=1 session_issued=yes status=200
19:41:01 INFO  agent     connect  → server/discover  Client probed server/discover without creating a session
19:41:01 INFO  agent     act      ← tools/call       Server Pod returned the tool observation / HTTP 200  session=no serving_pod=…-6v4m9
```

Columns are time, level, service, phase (agent only), MCP verb, message, then fields. The verb
and MCP messages are green and the phase is magenta when `LOG_COLOR` is on. Grepping one verb
across a run — `grep "tools/call"` — gives the client and server view of the same exchange.

The two protocol paths are meant to be read side by side. Legacy shows `initialize` →
`notifications/initialized` → `transport/stream` → `tools/list` → `tools/call`, with
`session=yes` throughout and one serving Pod. Stateless shows `server/discover` → `tools/list`
→ `tools/call`, `session=no` on every line, and `serving_pod=` changing between calls of a
single run.

At the default `LOG_LEVEL=INFO` the
stream carries startup lines, incoming requests, and MCP request/response pairs only. Kubelet
probes, the UI's 15-second `/api/system` poll, static assets, and third-party client chatter
(`httpx`, `kubernetes_asyncio`, the OpenTelemetry exporters) are demoted to `DEBUG`.

```bash
# MCP protocol traffic only
kubectl logs -n mcp-stateless-demo deployment/ops-mcp-stateless --tail=200 | grep MCP

# Bring the probes, polls, and client logs back for one deployment
kubectl set env -n mcp-stateless-demo deployment/ops-mcp-stateless LOG_LEVEL=DEBUG
kubectl set env -n mcp-stateless-demo deployment/ops-mcp-stateless LOG_LEVEL-
```

`LOG_LEVEL`, `LOG_FORMAT`, `LOG_COLOR`, and the demoted path list `LOG_QUIET_PATHS` are set in
`k8s/configmap.yaml`. Set `LOG_FORMAT=json` for one deployment when something needs to parse
the stream — that mode also carries `trace_id` and `span_id`, which the console format omits
because the traces themselves are in Jaeger.

### Reading one run as a sequence

The agent logs one line per step of the interaction shown on deck page 11 (`ui/mcp-problem.html`),
tagged with its phase and a short `run=` id. The MCP servers log the matching protocol and
backend legs. Follow a single run with:

```bash
kubectl logs -n mcp-stateless-demo deployment/mcp-protocol-agent --tail=400 | grep "run=47411019"
```

| Deck step | Log line (`event=` on agent lines) | Service |
| --- | --- | --- |
| 01–04 discovery and catalog | `mcp.server_discover.*`, `mcp.tools_list.*`, `registry.updated` | agent |
| | `MCP request received` / `MCP response sent` | server |
| 05 user intent | `Run queued` (carries the question) | agent |
| 06–07 model turn | `llm.request`, `llm.response` (proposed tool, duration, finish reason) | agent |
| harness governs | `tool.validated`, or `Harness rejected the model proposal: …` at WARNING | agent |
| 08 `tools/call` | `mcp.tools_call.request` / `MCP request received` / `MCP tool started` | agent, server |
| 09–10 backend | `Kubernetes API request` / `Kubernetes API response` | server |
| 11 result | `MCP tool completed`, `MCP response sent`, `mcp.tool.result` (with `serving_pod`) | server, agent |
| 12–13 observe and decide | `observation.appended`, `react.decision` | agent |
| 14 answer | `Run completed` (`serving_pods`, `iterations`, `negotiated_version`) | agent |

Event payloads themselves — full JSON-RPC bodies, tool schemas, model messages, the final
answer — stay in the SSE stream and the trace. The logs carry identifiers and outcomes only.

If rebuilt images are not reflected in running Pods, load them again and restart only the new deployments:

```bash
kind load docker-image mcp-protocol-agent:local --name mcp-demo
kind load docker-image mcp-legacy-server:local --name mcp-demo
kind load docker-image mcp-stateless-server:local --name mcp-demo
kubectl rollout restart deployment -n mcp-stateless-demo
```

If `mcp-scale.localtest.me` does not resolve, verify the ingress and use a temporary port-forward:

```bash
kubectl get ingress -n mcp-stateless-demo
kubectl port-forward -n mcp-stateless-demo service/mcp-protocol-agent 18082:8080
```

Then open `http://127.0.0.1:18082`.

## 13. Remove Only The Application Workloads

```bash
kubectl delete namespace mcp-stateless-demo
```

The demo-local Collector, Jaeger, ingress controller, and host Ollama remain running.

## 14. Remove The Whole Disposable Cluster

```bash
kind delete cluster --name mcp-demo
```

This removes all Kubernetes resources created by this runbook. It does not remove the three local Docker images or the Ollama model.
