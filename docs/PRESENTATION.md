# Presentation Guide

This is the recommended public walkthrough for the MCP Protocol Evolution Lab. Use deterministic Walkthrough mode first so the session does not depend on model latency or output variability.

## Before the Session

From the repository root:

```bash
python3 scripts/demo.py check
python3 scripts/demo.py up
python3 scripts/demo.py smoke-test
```

Keep these tabs open:

1. MCP Protocol Evolution: <http://mcp-scale.localtest.me:8080>
2. Jaeger: <http://jaeger.localtest.me:16686>
3. Optional Tool Calling Basics: <http://tool-calling.localtest.me:8081>
4. Optional MCP Reuse: <http://mcp-ops.localtest.me:8082>

Use the corresponding `127.0.0.1` address and port if `localtest.me` is filtered by the network.

## Suggested Agenda

| Segment | Time | Question answered |
|---|---:|---|
| Why MCP? | 4 min | What integration problem does a shared capability protocol solve? |
| Constant harness boundary | 3 min | What remains the model's job, and what remains the application's job? |
| 2025 handshake path | 7 min | How do initialization and session ownership appear on the wire? |
| 2026 stateless path | 8 min | What changes when each request is self-contained? |
| Trace comparison | 3 min | How do we prove which server Pod executed each operation? |
| Optional Ollama repeat | 3–5 min | Does a real local model use the same discovered contracts? |

## 1. Open With “Why MCP?”

Open the default UI and select **Why MCP?** in the header. Use the architecture briefing to establish the progression:

```text
many custom host-to-tool adapters
  -> shared MCP boundary
  -> server-owned capability catalog
  -> generic host discovery and invocation
```

Return to the lab UI after framing the problem.

## 2. Establish the Harness Boundary

Use this distinction throughout the presentation:

> The model proposes a tool name and JSON arguments. The application harness validates that proposal, invokes the MCP client, stores the observation, and decides whether another model turn is required.

MCP standardizes capability discovery and invocation. It does not replace the model, the ReAct loop, application policy, credentials, or backend execution.

Point out that both protocol choices use the same question, harness, two discovered tools, Kubernetes API, model option, and telemetry backend. Only the MCP bootstrap, request context, and session/routing behavior change.

## 3. Run the 2025 Handshake Path

Select **2025 Handshake** and **Walkthrough**, keep the default question, and choose **Run comparison path**.

Open these timeline events in sequence:

1. `initialize`: show the client and server implementation metadata.
2. `mcp.initialize.response`: show the negotiated `2025-11-25` version and issued `Mcp-Session-Id`.
3. `notifications/initialized`: show completion of the handshake.
4. `tools/list`: show the server-owned tool names and JSON Schemas.
5. `llm.request` and `llm.response`: distinguish proposal from execution.
6. `tool.validated`: show harness validation against the discovered schema.
7. `mcp.tools_call.request`: show the session ID sent back to the server.
8. `observation.appended`: show the structured result entering model-visible state.

Use **Serving Pods** to show that the session-bound flow uses the single legacy server Pod.

## 4. Run the 2026 Stateless Path

Select **2026 Stateless** and **Walkthrough**, then run the same question.

Compare the corresponding events:

1. `server/discover` replaces the initialize/initialized handshake.
2. No event contains `Mcp-Session-Id`.
3. Each request carries its protocol, method, client, capability, and trace context.
4. `tools/list` returns the same two operations contracts.
5. The same validation, ReAct observation, and stop decisions remain visible.
6. **Serving Pods** can contain multiple names from the three-replica stateless Deployment.

State the routing claim carefully:

> The protocol no longer binds later requests to a session owner, so any compatible replica may handle them. Kubernetes does not guarantee that every request selects a different Pod.

## 5. Compare the Traces

Open each completed run in Jaeger using its direct link.

The legacy trace should contain:

```text
mcp-protocol-agent
  -> ops-mcp-legacy
     -> Kubernetes API
```

The stateless trace should contain:

```text
mcp-protocol-agent
  -> ops-mcp-stateless
     -> Kubernetes API
```

Expand `agent.run`, `mcp.bootstrap`, `react.iteration`, `llm.reason`, `tool.dispatch`, the MCP client/server spans, and the Kubernetes client span. Use the Pod attributes to connect the UI timeline to concrete replicas.

## 6. Optional Ollama Repeat

Only use this section when `python3 scripts/demo.py check` reports that Ollama and `gemma4:12b` are ready.

Select **2026 Stateless + Ollama** and repeat the default question. Show that the model now supplies the native tool-call proposal while discovery, validation, dispatch, observation, sessionless requests, and telemetry remain unchanged.

If Ollama is slow or unavailable, return to Walkthrough mode. That changes only the source of the model decision.

## Supporting Demos

The default UI links to two supporting consoles:

- **Tool Calling Basics** contrasts an in-process Python tool with a REST-backed tool.
- **MCP Reuse** demonstrates canonical MCP discovery and invocation without the protocol-version comparison.

They are useful for a longer workshop but are not required for the default protocol presentation.

## Recovery During a Presentation

Check status without modifying the cluster:

```bash
python3 scripts/demo.py status
```

Rebuild, reapply, restart local-image workloads, and wait for readiness:

```bash
python3 scripts/demo.py up
```

Run the guaranteed presentation path again:

```bash
python3 scripts/demo.py smoke-test
```

If Jaeger is temporarily unavailable, the browser timeline still contains the complete logical and wire sequence.

## Teardown

After the workshop:

```bash
python3 scripts/demo.py down
```

This deletes only the helper-managed kind cluster named by `DEMO_CLUSTER_NAME`, which defaults to `mcp-demo`.
