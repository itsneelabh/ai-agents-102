# MCP Protocol Evolution Demo

This repository is a presentation-oriented lab for comparing the canonical MCP `2025-11-25` handshake/session flow with the sessionless `2026-07-28` protocol. Both paths use the same observable ReAct harness, discover the same Kubernetes tools, answer the same operations question, and export distributed traces to Jaeger.

The default browser experience is the **MCP Protocol Evolution Lab**. Supporting Tool Calling Basics and MCP Reuse consoles remain available from its navigation bar. This is educational code, not a production agent framework.

## Demo and Presentation Links

After running the setup, open these links directly:

| Surface | Friendly URL | Direct fallback |
|---|---|---|
| **MCP Protocol Evolution — default demo** | <http://mcp-scale.localtest.me:8080> | <http://127.0.0.1:8080> |
| **Why MCP? — interactive presentation** | <http://mcp-scale.localtest.me:8080/static/mcp-problem.html> | <http://127.0.0.1:8080/static/mcp-problem.html> |
| Tool Calling Basics | <http://tool-calling.localtest.me:8081> | <http://127.0.0.1:8081> |
| MCP Reuse | <http://mcp-ops.localtest.me:8082> | <http://127.0.0.1:8082> |
| Jaeger traces | <http://jaeger.localtest.me:16686> | <http://127.0.0.1:16686> |

For the recommended talk track and demo sequence, use the [Presentation Guide](docs/PRESENTATION.md).

`localtest.me` and its wildcard names normally resolve to `127.0.0.1`. Use the direct fallback if a network blocks that DNS behavior.

## Prerequisites

Install and start these tools before using the repository. The helper checks them but does not install or configure host software.

| Tool | Requirement |
|---|---|
| Python | 3.11 or newer |
| Container runtime | Docker is the tested path; Podman is an untested compatibility path and requires a kind-compatible configuration |
| kind | A current installation capable of using the selected container runtime |
| kubectl | A current client installation |
| Network | Required on the first run to pull container images and Python packages |

Ollama and `gemma4:12b` are optional. The deterministic **Walkthrough** mode exercises both real MCP servers, Kubernetes, and telemetry without calling a model.

The setup does not require ingress-nginx, Prometheus, Loki, or Grafana. It creates a disposable kind cluster containing the demo applications, an OpenTelemetry Collector, and Jaeger.

## Quick Start

Run from the repository root:

```bash
python3 scripts/demo.py check
python3 scripts/demo.py up
python3 scripts/demo.py smoke-test
```

`check` is read-only. It reports missing or unavailable prerequisites and never installs anything.

`up` creates or updates the managed `mcp-demo` cluster, builds the four checked-in application images, deploys the resources, waits for readiness, and prints the URLs listed in [Demo and Presentation Links](#demo-and-presentation-links).

Start in the default UI with **2025 Handshake + Walkthrough**, then repeat with **2026 Stateless + Walkthrough**. The walkthrough driver is deterministic; the MCP servers, Kubernetes calls, schemas, wire payloads, and traces are live.

### Optional Ollama Mode

To let a real local model choose the discovered tools, start Ollama and make the model available before running `up`:

```bash
ollama pull gemma4:12b
python3 scripts/demo.py check
```

The Pods use `http://host.docker.internal:11434`. This path is tested with Docker Desktop and OrbStack on macOS. Other runtime and host-network combinations may require adapting `OLLAMA_BASE_URL`; Walkthrough mode remains available.

## What the Default Demo Shows

The UI keeps the application question and ReAct loop constant while changing the MCP wire contract:

| Concern | 2025 Handshake | 2026 Stateless |
|---|---|---|
| Bootstrap | `initialize` and `notifications/initialized` | `server/discover` |
| Session | Server issues `Mcp-Session-Id` | No protocol session ID |
| Request context | Negotiated once | Sent on every request |
| Replica routing | Later calls return to the session owner | Any compatible replica can serve a request |
| Unchanged | Same question, tools, harness, Kubernetes API, model option, and Jaeger backend | Same |

The default topology contains one protocol agent, one legacy MCP server Pod, and three stateless MCP server Pods. Namespace-scoped RBAC permits only read access to Deployments and Pods.

Every run exposes:

- the MCP bootstrap and wire payloads;
- live `tools/list` schemas and the harness registry;
- model or deterministic tool-call proposals;
- harness validation, dispatch, observation, and stop decisions;
- serving Pod identities and protocol/session facts;
- a trace ID and direct Jaeger link.

Use the **Why MCP?** link in the default UI, or open the [interactive presentation](http://mcp-scale.localtest.me:8080/static/mcp-problem.html) directly, for the accompanying architecture briefing.

## Lifecycle Commands

```bash
# Read-only prerequisite report
python3 scripts/demo.py check

# Create or update the disposable cluster and applications
python3 scripts/demo.py up

# Show all workloads and URLs
python3 scripts/demo.py status

# Exercise both deterministic protocol paths and confirm their traces
python3 scripts/demo.py smoke-test

# Run repository tests and render the local Kubernetes manifests
python3 scripts/demo.py verify

# Also build all four application images
python3 scripts/demo.py verify --full

# Delete only the managed kind cluster named mcp-demo
python3 scripts/demo.py down
```

The helper marks clusters it creates. It refuses to modify or delete an existing cluster with the same name when that marker is absent. Use another `DEMO_CLUSTER_NAME`, or use `down --force` only after independently verifying an unmarked cluster is safe to remove.

Override the cluster name or runtime when needed:

```bash
DEMO_CLUSTER_NAME=my-agent-demo python3 scripts/demo.py up
DEMO_CONTAINER_RUNTIME=podman python3 scripts/demo.py check
```

## Presenting the Lab

Use the [Presentation Guide](docs/PRESENTATION.md) for the recommended sequence, talk track, trace landmarks, deterministic fallback, and recovery steps. The detailed [protocol demo runbook](mcp-stateless-demo/docs/RUNBOOK.md) retains the original ingress-based standalone deployment for maintainers; public users should start with the root quick start.

Supporting material:

- [Protocol presenter script](mcp-stateless-demo/docs/DEMO_SCRIPT.md)
- [Local Tool Anatomy prequel](local-tools-demo/README.md)
- [Tool Calling live runbook](docs/KIND_JAEGER.md)
- [MCP Reuse runbook](docs/MCP_OPS_RUNBOOK.md)
- [Architecture and teaching plan](docs/HOLISTIC_DEMO_PLAN.md)

## Repository Layout

| Path | Purpose |
|---|---|
| `mcp-stateless-demo/` | Default protocol comparison UI, agent, legacy server, stateless server, and detailed runbook |
| `src/tool_calling_demo/` | Supporting Tool Calling Basics and MCP Reuse applications |
| `k8s/local/` | Combined no-ingress localhost overlay used by `scripts/demo.py` |
| `k8s/base/` | Supporting application and original ingress manifests |
| `local-tools-demo/` | Laptop-only tool definition and registry walkthrough |
| `docs/` | Presenter, operations, architecture, and implementation material |
| `tests/` | Offline orchestration, telemetry, Ollama parsing, and preflight tests |

## Security Boundary

The MCP services are unauthenticated and intended only for this disposable localhost demonstration. All exposed NodePorts bind to `127.0.0.1` through the checked-in kind configuration. Do not deploy these resources to a shared or internet-accessible cluster without authentication, authorization, transport security, and network controls.
