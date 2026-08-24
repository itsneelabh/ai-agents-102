# Observable AI Agent Tool Calling Demos

This repository is a presentation-oriented lab for showing where an LLM's tool-call proposal ends and where an agent harness takes responsibility for validation, execution, state, and observability.

The main local setup includes two browser demonstrations:

1. **Tool Calling Basics** compares an in-process Python tool with a REST-backed tool.
2. **Kubernetes Operations MCP** discovers server-owned tools at runtime and invokes them through a generic MCP client.

An optional advanced lab compares stateful MCP `2025-11-25` with the sessionless `2026-07-28` protocol. This is educational code, not a production agent framework.

## Prerequisites

Install and start these tools before using the repository. The repository checks them but does not install or configure host software.

| Tool | Requirement |
|---|---|
| Python | 3.11 or newer |
| Container runtime | Docker is the tested path; Podman is an untested compatibility path and requires a kind-compatible configuration |
| kind | A current installation capable of using the selected container runtime |
| kubectl | A current client installation |
| Network | Required on the first run to pull container images and Python packages |

Ollama and `gemma4:12b` are optional. The deterministic presentation mode works without either one.

The default localhost path does not require ingress-nginx, Prometheus, Loki, or Grafana. It creates a disposable kind cluster containing only the applications, an OpenTelemetry Collector, and Jaeger.

## Quick Start

Run all commands from the repository root:

```bash
python3 scripts/demo.py doctor
python3 scripts/demo.py up
python3 scripts/demo.py smoke-test
```

`doctor` is read-only. It reports missing or unavailable prerequisites and exits without installing anything.

`up` creates or updates the `mcp-demo` kind cluster, builds the application image, deploys the checked-in resources, waits for readiness, and prints the local URLs:

| Surface | URL |
|---|---|
| Tool Calling Basics | <http://127.0.0.1:8080> |
| MCP Operations | <http://127.0.0.1:8081> |
| MCP server for Inspector | <http://127.0.0.1:8082/mcp> |
| Jaeger | <http://127.0.0.1:16686> |

Start with **Mock** or **Protocol walkthrough** in both consoles. These modes are deterministic and do not call Ollama.

### Optional Ollama Mode

To use the real local model, start Ollama and make `gemma4:12b` available before running `up`:

```bash
ollama pull gemma4:12b
python3 scripts/demo.py doctor
```

The Pods use `http://host.docker.internal:11434`. This is tested with Docker Desktop and OrbStack on macOS. Other container-runtime and host-network combinations may require adapting `OLLAMA_BASE_URL`; deterministic mode is unaffected.

## Lifecycle Commands

```bash
# Read-only prerequisite report
python3 scripts/demo.py doctor

# Create or update the disposable cluster and applications
python3 scripts/demo.py up

# Show workloads and URLs
python3 scripts/demo.py status

# Exercise both deterministic scenarios
python3 scripts/demo.py smoke-test

# Run repository tests and render the Kubernetes manifests
python3 scripts/demo.py verify

# Also build the application image during verification
python3 scripts/demo.py verify --full

# Delete only the kind cluster named mcp-demo
python3 scripts/demo.py down
```

The helper marks clusters that it creates. It refuses to modify or delete an existing cluster with the same name when that marker is absent. Use a different `DEMO_CLUSTER_NAME`; use `down --force` only after independently verifying an unmarked cluster is safe to remove.

Override the cluster name or runtime explicitly when needed:

```bash
DEMO_CLUSTER_NAME=my-agent-demo python3 scripts/demo.py up
DEMO_CONTAINER_RUNTIME=podman python3 scripts/demo.py doctor
```

## What the Demonstrations Show

### Tool Calling Basics

The question asks whether `demo-laptop-13` is available and can ship to Austin. The harness exposes:

- `catalog_lookup`: a Python callable in the agent process.
- `shipping_quote`: an HTTP adapter calling a separate Kubernetes Deployment.

The console exposes the observable ReAct sequence:

```text
model request with tool schemas
  -> structured tool-call proposal
  -> registry lookup and argument validation
  -> Python or REST execution
  -> tool observation appended to message state
  -> continue or return the final answer
```

### Kubernetes Operations MCP

The MCP agent uses the official SDK's generic Streamable HTTP client to:

```text
initialize
  -> tools/list
  -> build a runtime registry from server-owned schemas
  -> send those schemas to the model
  -> validate the proposal against the discovered schema
  -> tools/call
  -> append the structured result as an observation
```

The read-only server exposes workload, Pod, recent-log, and Jaeger trace tools. Its namespace-scoped ServiceAccount can read the required Kubernetes resources but cannot mutate workloads.

### Observability

Both applications export OpenTelemetry traces, metrics, and logs to the local Collector. The minimalist setup sends traces to Jaeger, exposes Prometheus-format metrics from the Collector, and writes application logs through the Collector's debug exporter.

Each run returns a trace ID and a direct Jaeger link. The trace distinguishes model selection, harness dispatch, internal execution, REST or MCP boundaries, and downstream Kubernetes API calls.

## Presenting the Lab

Use [Presentation Guide](docs/PRESENTATION.md) for the recommended sequence, talk track, trace landmarks, and deterministic fallback. More detailed operational references remain available:

- [Tool Calling live runbook](docs/KIND_JAEGER.md)
- [MCP Operations runbook](docs/MCP_OPS_RUNBOOK.md)
- [Local Tool Anatomy prequel](local-tools-demo/README.md)
- [Stateless MCP advanced lab](mcp-stateless-demo/README.md)
- [Architecture and teaching plan](docs/HOLISTIC_DEMO_PLAN.md)

The older runbooks describe the original shared `travel-demo` observability environment and `*.localtest.me` ingress routes. New users should begin with the localhost quick start above.

## Repository Layout

| Path | Purpose |
|---|---|
| `src/tool_calling_demo/` | Main harnesses, APIs, tools, MCP server, and telemetry |
| `k8s/base/` | Original application and full observability manifests |
| `k8s/local/` | Minimal standalone localhost overlay used by `scripts/demo.py` |
| `local-tools-demo/` | Laptop-only tool definition and registry walkthrough |
| `mcp-stateless-demo/` | Isolated legacy-versus-stateless MCP comparison |
| `docs/` | Presenter, operations, architecture, and implementation material |
| `tests/` | Offline orchestration, telemetry, Ollama parsing, and preflight tests |

Generated telemetry under `telemetry/latest/` is intentionally ignored. Run the offline workflow if you want to create a local static trace viewer:

```bash
PYTHONPATH=src python3 -m tool_calling_demo run
```

## Security Boundary

The MCP endpoints are unauthenticated and intended only for the disposable localhost demonstration. NodePorts bind to `127.0.0.1` through the checked-in kind configuration. Do not deploy these manifests to a shared or internet-accessible cluster without adding authentication, authorization, transport security, and network controls.
