# MCP Stateless Protocol Evolution Demo

This isolated demo compares the canonical MCP `2025-11-25` handshake/session flow with the final handshake-free `2026-07-28` flow. Both paths run the same ReAct harness, discover the same two Kubernetes tools, and produce the same operations answer.

The implementation is self-contained under this directory. Application resources live in `mcp-stateless-demo`; the runbook also provides a disposable local `kind` configuration plus minimal Jaeger and OpenTelemetry Collector resources in the service names and namespaces expected by the application. Ollama continues to run on the host.

Image builds use digest-pinned Python and exact dependency constraints so the presentation can be rebuilt without silently changing SDK transitive packages.

## Components

| Component | Runtime | Replicas | Purpose |
|---|---|---:|---|
| `mcp-protocol-agent` | Python, MCP SDK `2.0.0` | 1 | UI, ReAct loop, Ollama calls, protocol-aware client, wire capture |
| `ops-mcp-legacy` | Python, MCP SDK `1.27.2` | 1 | Canonical `initialize` and `Mcp-Session-Id` comparison path |
| `ops-mcp-stateless` | Python, MCP SDK `2.0.0` | 3 | `server/discover` and sessionless request path |

All three applications export OpenTelemetry to the configured Collector. Jaeger shows the agent, selected MCP server Pod, tool execution, and Kubernetes API call in one trace.

## Start Here

- For the repository's default no-ingress setup, run `python3 scripts/demo.py up` from the repository root.
- Create an isolated ingress-based cluster, build, deploy, and troubleshoot: [docs/RUNBOOK.md](docs/RUNBOOK.md)
- Presenter walkthrough: [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md)
- Default live UI: `http://mcp-scale.localtest.me:8080`

The modern path uses the final MCP `2026-07-28` protocol and stable Python SDK `2.0.0`, both released July 28, 2026. Dependency versions remain exactly pinned so the captured wire behavior is reproducible.
