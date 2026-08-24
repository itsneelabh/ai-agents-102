# Run The Live Demo In kind

The primary demo is a browser console backed by long-running Kubernetes Deployments. It does not depend on generated HTML trace files.

## Topology

```text
Browser
  -> tool-calling.localtest.me
  -> tool-calling-agent Pod
       |-- catalog_lookup() in process
       |-- HTTP -> shipping-api Pod
       |-- HTTP -> host Ollama gemma4:12b

agent + shipping-api
  -> OTLP/gRPC -> Collector in agent-demo
       |-- traces -> Jaeger in travel-demo
       |-- logs -> Loki in travel-demo
       |-- metrics -> Prometheus exporter :8889
```

## 1. Verify Ollama

```bash
ollama list
curl -s http://127.0.0.1:11434/api/tags
PYTHONPATH=src python3 -m tool_calling_demo preflight --live
```

The preflight verifies that a Pod can reach `http://host.docker.internal:11434`, that `gemma4:12b` is installed, and that it can return a structured tool call.

## 2. Build And Deploy

```bash
docker build -t tool-calling-demo:local .
kind load docker-image tool-calling-demo:local --name mcp-demo
kubectl --context kind-mcp-demo apply -k k8s/base

kubectl --context kind-mcp-demo rollout status deployment/tool-calling-agent -n agent-demo
kubectl --context kind-mcp-demo rollout status deployment/shipping-api -n agent-demo
kubectl --context kind-mcp-demo get pods,svc,ingress -n agent-demo
```

Expected long-running Pods:

```text
otel-collector-*       1/1 Running
shipping-api-*         1/1 Running
tool-calling-agent-*   1/1 Running
```

## 3. Run From The Browser

Open <http://tool-calling.localtest.me>.

1. Leave **Mock** selected and click **Run scenario**.
2. Watch the ReAct timeline progress through reason, act, observe, and decide.
3. Select events to inspect tool arguments, results, trace IDs, and span IDs.
4. Compare `catalog_lookup` as an internal function with `shipping_quote` as a REST API.
5. Click **Open trace in Jaeger** and expand `agent.run`.
6. Return to the console, select **Ollama**, and run the same question.

The normal result is three iterations and two tool calls. Mock mode is deterministic; Ollama wording and latency can vary.

## 4. Verify From The Terminal

System connectivity:

```bash
curl -s http://tool-calling.localtest.me/api/system | jq .
```

Create a mock run:

```bash
curl -s -X POST http://tool-calling.localtest.me/api/runs \
  -H 'Content-Type: application/json' \
  --data '{"question":"Can we ship demo-laptop-13 to Austin, TX?","mode":"mock"}' | jq .
```

Use the returned URLs to inspect state or follow the event stream:

```bash
curl -s http://tool-calling.localtest.me/api/runs/RUN_ID | jq .
curl -N http://tool-calling.localtest.me/api/runs/RUN_ID/events
```

## 5. Inspect The Trace

Open the run's direct `trace_url`, or open <http://jaeger.localtest.me> and select `tool-calling-agent`.

The REST path must contain this parent chain:

```text
tool.dispatch
  -> tool.api shipping_quote
     -> HTTP POST /v1/shipping/quote       service: tool-calling-agent
        -> POST /v1/shipping/quote         service: shipping-api
```

The internal path ends at `tool.internal catalog_lookup` in `tool-calling-agent`; there is no server span because no process or network boundary was crossed.

## 6. Inspect Logs And Metrics

Pod logs:

```bash
kubectl --context kind-mcp-demo logs -n agent-demo deployment/tool-calling-agent --tail=100
kubectl --context kind-mcp-demo logs -n agent-demo deployment/shipping-api --tail=100
```

Loki uses this LogQL structured-metadata filter, replacing `TRACE_ID`:

```logql
{service_name=~"tool-calling-agent|shipping-api"} | trace_id = "TRACE_ID"
```

For direct metric verification:

```bash
kubectl --context kind-mcp-demo port-forward -n agent-demo svc/otel-collector 18889:8889
curl -s http://127.0.0.1:18889/metrics \
  | rg 'agent_runs|agent_tool_calls|agent_llm_duration|shipping_quotes'
```

## 7. Troubleshooting

If the console is unavailable:

```bash
kubectl --context kind-mcp-demo get ingress,pods -n agent-demo
curl -i http://tool-calling.localtest.me/health/ready
```

If only Ollama mode fails:

```bash
PYTHONPATH=src python3 -m tool_calling_demo preflight --live
kubectl --context kind-mcp-demo exec -n agent-demo deployment/tool-calling-agent -- \
  python -c 'import urllib.request; print(urllib.request.urlopen("http://host.docker.internal:11434/api/tags").status)'
```

If traces are absent:

```bash
kubectl --context kind-mcp-demo logs -n agent-demo deployment/otel-collector --tail=150
kubectl --context kind-mcp-demo get svc -n travel-demo jaeger
```

Jaeger, Loki, and Prometheus in this local stack are not persistent. Restarting those Pods removes prior telemetry.
