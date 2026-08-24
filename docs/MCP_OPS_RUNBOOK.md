# Run and Present the Kubernetes Operations MCP Demo

This is the second demo in the teaching sequence. Present the Tool Calling Basics demo first at <http://tool-calling.localtest.me>, then use this demo to explain discovery and reuse.

## 1. Live Endpoints

| Surface | URL |
|---|---|
| MCP Operations console | <http://mcp-ops.localtest.me> |
| MCP server for Inspector | <http://ops-mcp.localtest.me/mcp> |
| Agent OpenAPI | <http://mcp-ops.localtest.me/api/docs> |
| Jaeger | <http://jaeger.localtest.me> |
| Tool Calling Basics | <http://tool-calling.localtest.me> |

The console and server are long-running Kubernetes Deployments in `agent-demo`. The MCP server endpoint is unauthenticated for this local educational environment only.

## 2. Prerequisites

```bash
kubectl config current-context
ollama list
curl -s http://127.0.0.1:11434/api/tags | jq .
```

Expected:

- context: `kind-mcp-demo`;
- model: `gemma4:12b`;
- existing Collector, Jaeger, Loki, Prometheus, and ingress-nginx are running.

## 3. Build and Deploy

From the repository root:

```bash
docker build -t tool-calling-demo:local .
kind load docker-image tool-calling-demo:local --name mcp-demo
kubectl --context kind-mcp-demo apply -k k8s/base/mcp-ops

kubectl --context kind-mcp-demo rollout status deployment/ops-mcp-server -n agent-demo
kubectl --context kind-mcp-demo rollout status deployment/mcp-ops-agent -n agent-demo
kubectl --context kind-mcp-demo get deploy,pod,svc,ingress -n agent-demo
```

Expected new Deployments:

```text
mcp-ops-agent     1/1 ready
ops-mcp-server    1/1 ready
```

The original `tool-calling-agent` and `shipping-api` remain independently available.

## 4. Pre-Demo Checks

```bash
curl -s http://mcp-ops.localtest.me/health/ready | jq .
curl -s http://mcp-ops.localtest.me/api/system | jq .
curl -s http://mcp-ops.localtest.me/api/tools | jq .
```

Expected readiness:

```json
{
  "status": "ready",
  "discovered_tools": 4
}
```

`GET /api/tools` must identify its live source as the `ops-mcp-server` Service and return:

- `list_workloads`
- `get_pod_status`
- `get_recent_logs`
- `get_trace_summary`

These definitions come from `tools/list`. They do not exist in the agent runtime source.

## 5. Browser Walkthrough

Open <http://mcp-ops.localtest.me>.

### Deterministic protocol walkthrough

1. Keep **Protocol walkthrough** selected.
2. Use the default operations question.
3. Click **Run inspection**.
4. Select the `initialize` wire request and response.
5. Select the `tools/list` wire response and inspect all four schemas.
6. Select `registry.updated` and show that the harness registry uses the server response.
7. Select the first `llm.request` and show that the same discovered schemas were sent to the model driver.
8. Select each `tools/call` request and response.
9. Select `observation.appended` and show the model-visible tool message.
10. Open the exact trace in Jaeger.

The protocol walkthrough uses a deterministic in-process driver. It chooses the first two discovered, argument-free tools in server order. It is for a stable protocol explanation, not a model-intelligence claim.

### Real Ollama walkthrough

1. Select **Ollama**.
2. Run the same question.
3. Open the first `llm.request`; verify `model=gemma4:12b` and that its tools came from discovery.
4. Open `llm.response`; show the native Ollama tool-call proposal.
5. Follow the MCP request, server result, and observation.
6. Compare the next model request with the first one; it now contains the tool observation.
7. Read the final answer, then open its Jaeger trace.

The local model run normally takes longer than the deterministic walkthrough. Wording can vary.

## 6. What to Say During the Timeline

Use these concise explanations:

**Connect**

> The harness opens a generic Streamable HTTP client. `initialize` negotiates protocol version and server capabilities. The official MCP SDK creates these requests.

**Discover**

> `tools/list` returns names, descriptions, and JSON Schemas owned by the server. The agent converts them to Ollama function definitions at runtime.

**Reason**

> Ollama sees messages and the discovered schemas. It proposes a tool name and arguments. It does not send MCP traffic and it has no Kubernetes credentials.

**Invoke**

> The harness validates against the discovered schema, then calls the generic `ClientSession.call_tool(name, arguments)` path. The MCP server resolves the domain-specific implementation.

**Observe**

> The result returns as MCP structured content. The harness appends it to model-visible state and starts the next ReAct iteration.

**Reuse**

> The agent knows the MCP protocol, not these Kubernetes integrations. The same server can supply the tools to this harness or MCP Inspector.

## 7. Terminal-Only Run

Create a deterministic run:

```bash
curl -s -X POST http://mcp-ops.localtest.me/api/runs \
  -H 'Content-Type: application/json' \
  --data '{
    "question":"Inspect the agent-demo namespace. List its workloads and summarize Pod health and restarts.",
    "mode":"mock"
  }' | jq .
```

Use the returned values:

```bash
curl -s http://mcp-ops.localtest.me/api/runs/RUN_ID | jq .
curl -N http://mcp-ops.localtest.me/api/runs/RUN_ID/events
```

For the real model, change `"mode":"mock"` to `"mode":"ollama"`.

## 8. Jaeger Walkthrough

Open the run's `trace_url`, or select `mcp-ops-agent` in Jaeger.

The important parent chain is:

```text
agent.run                                      mcp-ops-agent
  mcp.discovery
    MCP initialize
      MCP initialize                           ops-mcp-server
    MCP tools/list
      MCP tools/list                           ops-mcp-server
  react.iteration
    llm.reason
    tool.dispatch
      MCP tools/call list_workloads
        MCP tools/call                         ops-mcp-server
          mcp.tool list_workloads
            HTTP GET deployments
    react.observe
  react.iteration
    llm.reason
    tool.dispatch
      MCP tools/call get_pod_status
        MCP tools/call                         ops-mcp-server
          mcp.tool get_pod_status
            HTTP GET pods
```

The Kubernetes API does not run the demo's OpenTelemetry SDK, so the trace ends at the MCP server's HTTP client span. That span still proves the downstream network operation, status, namespace, and resource type.

## 9. MCP Inspector

Start the official Inspector locally:

```bash
npx -y @modelcontextprotocol/inspector
```

In Inspector:

1. Choose **Streamable HTTP**.
2. Enter `http://ops-mcp.localtest.me/mcp`.
3. Leave authentication empty.
4. Connect and open **Tools**.
5. Run `list_workloads` with `{}`.
6. Run `get_pod_status` with `{}`.

This is the reuse proof: Inspector and the custom harness use the same server without a separate Kubernetes adapter.

If local DNS or ingress is unavailable, use a port-forward:

```bash
kubectl --context kind-mcp-demo port-forward -n agent-demo svc/ops-mcp-server 18080:8080
```

Then connect Inspector to `http://127.0.0.1:18080/mcp`.

## 10. Verify the Security Boundary

The server can read only selected resources in `agent-demo`:

```bash
kubectl --context kind-mcp-demo auth can-i list deployments.apps \
  -n agent-demo --as=system:serviceaccount:agent-demo:ops-mcp-server

kubectl --context kind-mcp-demo auth can-i create deployments.apps \
  -n agent-demo --as=system:serviceaccount:agent-demo:ops-mcp-server

kubectl --context kind-mcp-demo auth can-i list pods \
  -n travel-demo --as=system:serviceaccount:agent-demo:ops-mcp-server
```

Expected output:

```text
yes
no
no
```

The `mcp-ops-agent` Pod has `automountServiceAccountToken: false`; only the server receives the read-only identity.

## 11. Logs and Metrics

Correlated Pod logs:

```bash
kubectl --context kind-mcp-demo logs -n agent-demo deployment/mcp-ops-agent --tail=100
kubectl --context kind-mcp-demo logs -n agent-demo deployment/ops-mcp-server --tail=100
```

Loki query, replacing `TRACE_ID`:

```logql
{service_name=~"mcp-ops-agent|ops-mcp-server"} | trace_id = "TRACE_ID"
```

Metrics are exported through the existing Collector:

```text
mcp_agent_runs_total
mcp_agent_tool_calls_total
mcp_agent_discoveries_total
mcp_agent_llm_duration_seconds
mcp_server_tool_calls_total
```

## 12. Troubleshooting

### Console returns 503

```bash
kubectl --context kind-mcp-demo get pod,svc,ingress -n agent-demo
kubectl --context kind-mcp-demo logs -n agent-demo deployment/mcp-ops-agent --tail=150
```

The agent retries startup discovery while the MCP server becomes ready. A real local model run can temporarily consume enough host CPU to delay health responses; the probes allow several three-second failures before removing or restarting the Pod.

### Discovery fails

```bash
kubectl --context kind-mcp-demo exec -n agent-demo deployment/mcp-ops-agent -- \
  python -c 'import urllib.request; print(urllib.request.urlopen("http://ops-mcp-server:8080/health/live").read().decode())'
```

Check `MCP_ALLOWED_HOSTS` if the server reports HTTP 421, and `MCP_ALLOWED_ORIGINS` if it reports HTTP 403.

### Kubernetes tool fails

```bash
kubectl --context kind-mcp-demo describe role,rolebinding -n agent-demo ops-mcp-server-readonly
kubectl --context kind-mcp-demo logs -n agent-demo deployment/ops-mcp-server --tail=150
```

### Ollama mode fails

```bash
kubectl --context kind-mcp-demo exec -n agent-demo deployment/mcp-ops-agent -- \
  python -c 'import urllib.request; print(urllib.request.urlopen("http://host.docker.internal:11434/api/tags").status)'
```

Confirm that `gemma4:12b` is installed and Ollama is listening on the host.
