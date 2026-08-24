# MCP Stateless Protocol Evolution Demo Proposal

Status: Proposal only; revised for strict file and deployment isolation; not implemented  
Prepared: 2026-07-22  
Audience: Software engineers, API developers, architects, and engineering managers  
Target runtime: Existing `kind-mcp-demo` cluster and shared observability stack  
Target protocol: MCP `2026-07-28`, after final specification and stable SDK publication

## 1. Decision

Create a third, independently runnable demonstration focused on the change from the MCP `2025-11-25` handshake and session lifecycle to the stateless MCP `2026-07-28` protocol.

This should be a separate presentation surface in the same repository and cluster. Its implementation must be additive: no existing application source, dependencies, images, Kubernetes manifests, resources, or Pods may be modified or restarted.

Proposed URL:

```text
http://mcp-scale.localtest.me
```

The new demo should use Python for the agent, client, and MCP servers. Go interoperability is useful, but it is not required to explain the protocol change and would add a second implementation and telemetry stack.

The new demo will reuse existing shared software only through network endpoints:

- The existing `kind-mcp-demo` cluster and ingress controller.
- The OpenTelemetry Collector already running in `agent-demo`.
- Jaeger, Loki, Prometheus, and Grafana already running in `travel-demo`.
- Host Ollama with `gemma4:12b`.

Reusing these services does not permit changing their manifests or restarting their workloads.

### 1.1 Isolation Invariant

Implementation is allowed to add files only under `mcp-stateless-demo/`. These existing paths are protected:

```text
src/tool_calling_demo/
pyproject.toml
Dockerfile
k8s/
docs/testing-tutorial.html
docs/HOLISTIC_DEMO_PLAN.md
docs/MCP_OPS_DEMO_PLAN.md
docs/MCP_OPS_RUNBOOK.md
telemetry/
```

No implementation step may edit those paths without a new, explicit user decision that supersedes this proposal.

## 2. Place in the Learning Sequence

The three demos answer different questions:

| Stage | Demo | Question answered |
|---|---|---|
| 1 | Tool Calling Basics | How does a harness turn an LLM proposal into Python and REST execution? |
| 2 | Kubernetes Operations MCP | How does MCP standardize discovery and invocation so tools can be reused? |
| 3 | Stateless MCP Protocol Evolution | How does sessionless MCP improve remote deployment and Kubernetes scale-out? |

Keeping the third stage separate avoids introducing protocol-version migration while the audience is still learning basic MCP discovery and invocation.

## 3. Learning Outcomes

After the demonstration, the audience should be able to explain:

1. SDK-level `stateless_http=True` in a 1.x implementation is not the same as the handshake-free `2026-07-28` wire protocol.
2. The `initialize` and `notifications/initialized` handshake is removed in `2026-07-28`.
3. `Mcp-Session-Id` is removed from the new protocol.
4. `server/discover` lets a client learn server versions and capabilities without creating a protocol session.
5. Protocol version, client identity, and capabilities travel with each request.
6. `Mcp-Method`, `Mcp-Name`, and related headers make MCP traffic visible to HTTP infrastructure without parsing JSON-RPC bodies.
7. A stateless protocol does not prohibit application state; state must be represented by explicit handles in tool arguments and results.
8. Any compatible server replica can process a self-contained request.
9. Kubernetes Services do not guarantee that every HTTP request reaches a different Pod when connections are reused.
10. OpenTelemetry can correlate the agent, MCP client, selected server Pod, and downstream Kubernetes API in one trace.

## 4. Release Gate

As of 2026-08-03:

- MCP `2026-07-28` is the final current specification.
- Python SDK `2.0.0` is the stable v2 release and supports the final protocol.
- The demo pins Python SDK `2.0.0` exactly for reproducible builds.
- Python SDK `1.27.2` remains pinned only for the intentional `2025-11-25` comparison path.

Implementation targets the final `2026-07-28` specification and stable Python SDK v2. The two SDK generations remain isolated in separate images so the legacy comparison stays reproducible.

Official references:

- [MCP 2026-07-28 specification](https://modelcontextprotocol.io/specification/2026-07-28)
- [Latest MCP specification](https://modelcontextprotocol.io/specification/latest)
- [Official Python SDK on PyPI](https://pypi.org/project/mcp/)
- [Official Python SDK releases](https://github.com/modelcontextprotocol/python-sdk/releases)

## 5. User Experience

The first screen should be the live comparison workspace, not a landing page.

### 5.1 Run Control

Use a segmented protocol selector:

```text
[ 2025 Handshake ] [ 2026 Stateless ]
```

Both modes use the same operations question, tools, model, and expected answer. Only the MCP protocol path changes.

Default question:

```text
Inspect the mcp-stateless-demo namespace. List its workloads and summarize Pod health and restarts.
```

### 5.2 Comparison Strip

Keep a persistent comparison strip above the execution timeline:

| Field | 2025 Handshake | 2026 Stateless |
|---|---|---|
| Protocol | `2025-11-25` | `2026-07-28` |
| Bootstrap | `initialize` | `server/discover` |
| Session ID | Present in canonical stateful mode | Absent |
| Request metadata | Negotiated once | Included per request |
| Routing metadata | Primarily JSON-RPC body | `Mcp-Method`, `Mcp-Name`, `Mcp-Param-*` |
| Replica model | Session affinity or shared state may be required | No protocol affinity required |
| Serving Pod | Displayed from response and span data | Displayed from response and span data |

### 5.3 Execution Timeline

The timeline should retain the current phase colors and large selected-event panel.

Expected 2025 path:

```text
run.started
mcp.initialize.request
mcp.initialize.response
mcp.initialized.notification
mcp.tools_list.request
mcp.tools_list.response
llm.request
llm.response
mcp.tools_call.request
mcp.tools_call.response
observation.appended
run.completed
```

Expected 2026 path:

```text
run.started
mcp.server_discover.request
mcp.server_discover.response
mcp.tools_list.request
mcp.tools_list.response
llm.request
llm.response
mcp.tools_call.request
mcp.tools_call.response
observation.appended
run.completed
```

Selected events should display the exact HTTP headers, JSON-RPC payload, response payload, protocol version, serving Pod, trace ID, and span ID.

### 5.4 Final Answer

The final answer should remain beside the query. The business result should be equivalent in both modes so the audience can focus on the transport and deployment differences.

## 6. Proposed Architecture

```text
Browser
  -> mcp-scale.localtest.me
  -> namespace: mcp-stateless-demo
  -> mcp-protocol-agent (Python SDK v2)
       |-- visible ReAct loop
       |-- Ollama client -> host Ollama gemma4:12b
       |-- protocol-aware MCP client
       |     |-- 2025 endpoint: discover probe -> initialize fallback
       |     `-- 2026 endpoint: server/discover -> self-contained requests
       |
       +-> ops-mcp-legacy Service
       |    `-> ops-mcp-legacy Deployment, 1 replica, Python SDK v1
       |
       `-> ops-mcp-stateless Service
            `-> ops-mcp-stateless Deployment, 3 replicas, Python SDK v2

All services
  -> OTLP/gRPC -> otel-collector.agent-demo.svc.cluster.local:4317
  -> existing Jaeger, Loki, Prometheus, and Grafana in travel-demo
```

The existing `mcp-ops-agent`, `ops-mcp-server`, `tool-calling-agent`, and `shipping-api` deployments remain unchanged. The new workloads use distinct names, labels, Services, ServiceAccounts, ConfigMaps, RBAC, and Ingress resources in the dedicated `mcp-stateless-demo` namespace.

## 7. Dependency Isolation

Python SDK v2 is a breaking SDK release. It must not be added to the existing package, lock file, image, or build context.

Create a new top-level source and deployment tree:

```text
mcp-stateless-demo/
  agent-v2/
    pyproject.toml
    Dockerfile
    src/
  server-v1/
    pyproject.toml
    Dockerfile
    src/
  server-v2/
    pyproject.toml
    Dockerfile
    src/
  common/
  ui/
  k8s/
    kustomization.yaml
  docs/
```

Use completely separate image names:

```text
mcp-protocol-agent:local
mcp-legacy-server:local
mcp-stateless-server:local
```

The new Kustomize root is applied directly:

```text
kubectl apply -k mcp-stateless-demo/k8s
```

It must not be added to `k8s/base/kustomization.yaml` or any existing deployment script. The existing `src/tool_calling_demo`, root `pyproject.toml`, root `Dockerfile`, and `k8s` manifests are read-only reference material for this work.

The Kubernetes and Jaeger operations may be copied into the new tree. This deliberate duplication is preferred over extracting shared modules from the working demo. Code may be shared among the three new images through `mcp-stateless-demo/common`, because that directory belongs only to the new demo.

## 8. Ownership and Reuse

### Reuse as running shared services

- Host Ollama and `gemma4:12b` through its existing HTTP endpoint.
- OpenTelemetry Collector through its existing cross-namespace OTLP Service endpoint.
- Jaeger, Loki, Prometheus, and Grafana through their existing query and UI endpoints.
- Existing ingress controller through a new, independently owned Ingress resource.
- Existing `kind-mcp-demo` cluster without changing current namespaces or workloads.

### Copy as new files when useful

- ReAct loop patterns and observation handling.
- Read-only Kubernetes and Jaeger operation logic.
- Dark UI visual patterns, event timeline, payload viewer, and phase legend.
- OpenTelemetry span naming and structured log conventions.

Copied code becomes independently owned by `mcp-stateless-demo`. Later fixes are not automatically shared with the existing demos.

### New or changed

- Python SDK v2 client and server integration.
- Dedicated Python SDK v1 comparison server.
- `server/discover` bootstrap path.
- Protocol-version-aware wire observer.
- Capture of `Mcp-Method`, `Mcp-Name`, `Mcp-Protocol-Version`, and `_meta`.
- Removal of initialize events from the 2026 timeline.
- Response and span attribution to the serving Pod.
- Three-replica stateless MCP deployment.
- Protocol comparison UI and run API.
- Stateless-specific runbook and presentation script.

### Existing files that implementation may modify

None. The only existing artifact associated with this work is this already-added proposal document. An optional README link requires separate approval and is not part of implementation.

## 9. Kubernetes Demonstration Design

The demo must state the infrastructure claim precisely:

> The new protocol removes the requirement for a request to return to the replica that handled a previous request.

It must not claim:

> Kubernetes sends every MCP request to a different Pod.

Kubernetes load balancing is commonly performed per connection. HTTP keep-alive can cause multiple requests to use the same backend even when no session affinity exists.

Use two complementary proofs:

1. Every 2026 request shows no `Mcp-Session-Id` and includes all required protocol and client metadata.
2. A controlled scale or Pod replacement between discovery and invocation does not invalidate the client workflow.

For a visual replica demonstration, the dedicated demo client may close the HTTP connection between selected requests so the Service can select another backend. This behavior must be labeled as a presentation mechanism, not a protocol requirement.

Each server response should expose the serving Pod through demo response metadata or an `X-Demo-Serving-Pod` header. Every server span must include:

```text
k8s.namespace.name
k8s.deployment.name
k8s.pod.name
mcp.protocol.version
mcp.method.name
mcp.session.id.present
```

## 10. Trace Model

### 10.1 2025 Trace

```text
agent.run
  mcp.bootstrap
    MCP initialize
      POST /mcp                         service: ops-mcp-legacy
    MCP notifications/initialized
      POST /mcp                         service: ops-mcp-legacy
    MCP tools/list
      POST /mcp                         service: ops-mcp-legacy
  react.iteration
    llm.reason                          service: mcp-protocol-agent
    tool.dispatch
      MCP tools/call
        POST /mcp                       service: ops-mcp-legacy
          mcp.tool list_workloads
            HTTP GET deployments
```

### 10.2 2026 Trace

```text
agent.run
  mcp.bootstrap
    MCP server/discover
      POST /mcp                         service: ops-mcp-stateless
    MCP tools/list
      POST /mcp                         service: ops-mcp-stateless
  react.iteration
    llm.reason                          service: mcp-protocol-agent
    tool.dispatch
      MCP tools/call
        POST /mcp                       service: ops-mcp-stateless
          mcp.tool list_workloads
            HTTP GET deployments
```

The Jaeger comparison should make the missing initialization span obvious and show the Pod handling each server span.

## 11. Observability Requirements

### Traces

- One trace ID across browser-triggered run, LLM calls, MCP calls, and downstream APIs.
- W3C Trace Context propagated through MCP `_meta` as defined by the new specification.
- Protocol version and method headers recorded as safe span attributes.
- No prompts, credentials, ServiceAccount tokens, or authorization headers in spans.

### Logs

- Structured JSON logs from agent and all MCP replicas.
- Trace ID, span ID, protocol version, MCP method, and Pod name on relevant records.
- Loki query examples for a single trace and for requests distributed across Pods.

### Metrics

- Runs by protocol version and outcome.
- MCP requests by method, protocol version, server Pod, and status.
- LLM duration and tool-call count.
- Discovery cache hits and misses when supported.
- Protocol negotiation fallback count.

## 12. Implementation Increments

### Increment 1: Release validation and design lock

- Verify final specification publication.
- Verify stable Python SDK v2 publication and migration guide.
- Pin exact SDK versions.
- Confirm wire payloads and required headers against the final specification.

### Increment 2: Isolated source and operations layer

- Create the independent `mcp-stateless-demo` source tree and build contexts.
- Copy the required Kubernetes and Jaeger operations into the new tree.
- Do not import from or refactor `src/tool_calling_demo`.
- Add serving-Pod metadata without exposing it as an LLM tool argument.

### Increment 3: Protocol backends

- Add canonical 2025 comparison server.
- Add 2026 stateless server using Python SDK v2.
- Add protocol-aware client with 2025 fallback and 2026 discovery.
- Verify conformance-relevant requests manually and through SDK tests.

### Increment 4: Live comparison UI

- Add protocol selector and comparison strip.
- Add both event sequences and exact payload inspection.
- Keep query and final answer adjacent.
- Preserve timeline navigation behavior and phase legend.

### Increment 5: Kubernetes and observability proof

- Create the dedicated `mcp-stateless-demo` namespace and RBAC.
- Deploy one legacy replica and three stateless replicas.
- Export telemetry to the existing Collector without changing it.
- Record Pod identity in responses, logs, spans, and UI events.
- Demonstrate Pod replacement between discovery and invocation.
- Verify Jaeger, Loki, and Prometheus output.

### Increment 6: Documentation and rehearsal

- Write deployment runbook and demo script.
- Add before/after diagrams and expected traces.
- Rehearse stable, stateless, Pod replacement, and Ollama paths.

## 13. Estimated Scope

Expected reuse: the cluster, ingress controller, Ollama, and observability services are reused as running software. Existing application code is not reused by import or refactor. Concepts and selected implementation patterns may be copied into new files.

Expected new files:

| Area | Approximate scope |
|---|---:|
| Python v2 agent project and image | 4 to 6 files |
| Python v1 comparison server project and image | 3 to 5 files |
| Python v2 stateless server project and image | 3 to 5 files |
| New-demo common operations and telemetry | 2 to 4 files |
| Live comparison UI | 3 files |
| Independent namespace and Kubernetes manifests | 6 to 9 files |
| Documentation | 2 files |
| Existing application or deployment files modified | 0 files |

Total expected new-file surface: approximately 23 to 34 files.  
Estimated focused implementation time: 3 to 4 engineering days.

The larger file count is intentional. It buys dependency, build, deployment, and operational isolation from the working demos. Using a Go server would add approximately 1 to 2 days for Go module setup and Go OpenTelemetry instrumentation. It is excluded from the first version.

## 14. Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Future SDK API changes affect the demo | Keep the final SDK version pinned exactly and validate upgrades in isolated images |
| Existing demos regress | Enforce new-files-only implementation, separate build contexts, separate image names, and a separate namespace |
| Comparison misstates Kubernetes balancing | Explain connection reuse and prove lack of affinity through Pod replacement |
| UI becomes too dense | Keep this as a separate demo surface with one protocol comparison goal |
| Protocol payload reconstruction is mistaken for capture | Label reconstructed views and prefer actual HTTP hooks |
| Tool result differs between modes | Share operations only inside the new demo tree and compare deterministic mock results |
| Shared observability services are disrupted | Add only telemetry producers; do not modify or restart Collector, Jaeger, Loki, Prometheus, or Grafana |
| Telemetry conventions change | Keep explicit application spans and validate conventions during dependency upgrades |
| Demo requires destructive cluster permissions | Perform Pod replacement from the presenter terminal, not through agent RBAC |

## 15. Acceptance Criteria

The demo is ready when all of the following are true:

1. Existing Tool Calling Basics and Kubernetes Operations MCP demos remain operational.
2. No existing application source, dependency, image, manifest, Service, ConfigMap, RBAC resource, Ingress, or Pod was modified or restarted.
3. All new resources are independently removable by deleting the `mcp-stateless-demo` namespace.
4. Existing shared Ollama and observability software is reused without configuration changes or restarts.
5. The new UI can run the same question through both protocol versions.
6. The 2025 timeline shows initialization and the 2026 timeline does not.
7. The 2026 path uses `server/discover` and displays required HTTP routing headers.
8. No 2026 response uses `Mcp-Session-Id`.
9. The v2 server runs with at least three ready replicas.
10. A Pod replacement between discovery and tool invocation does not break the 2026 run.
11. The selected-event panel shows exact request and response payloads and headers.
12. Existing Jaeger shows the protocol method, version, and serving Pod on every MCP boundary.
13. Existing Loki can retrieve correlated agent and server logs by trace ID.
14. Existing Prometheus exposes protocol-version and method counters.
15. The Ollama path completes with `gemma4:12b` and produces the expected cluster summary.
16. The runbook provides a deterministic mock rehearsal before the live Ollama run.

## 16. Non-Goals

- Replacing the existing MCP Operations demo.
- Refactoring or importing code from the existing demo.
- Updating any existing dependency or container image.
- Modifying shared observability or Ollama configuration.
- Moving the agent harness or MCP server to Go in the first version.
- Production-grade high availability or security hardening.
- Benchmarking throughput between protocol versions.
- Claiming that statelessness guarantees even request distribution.
- Adding write access to Kubernetes resources.
- Implementing every new MCP extension in `2026-07-28`.

## 17. Recommendation

Implement against the final MCP `2026-07-28` specification and stable Python SDK v2.

All implementation must be additive under `mcp-stateless-demo/`. It must use separate images and a separate namespace. Existing shared software may be consumed only through its running network endpoints.

Keep both SDK generations pinned and isolated. Do not update, rebuild, restart, or redeploy either working demo outside this dedicated namespace.
