# Stateless MCP Presenter Script

Target length: 12 to 15 minutes

Audience: API engineers, architects, and engineering managers

## 1. Frame the Question (1 minute)

Open `http://mcp-scale.localtest.me`.

Say:

> The tool and business question will stay constant. We are changing only the MCP protocol path so we can see what sessionless remote tool calls change for Kubernetes deployment.

Point to the architecture flow and five dependency indicators. Explain that the agent and MCP servers are long-running Pods, Ollama runs on the host, and all telemetry goes through the existing OpenTelemetry Collector to Jaeger.

## 2. Establish the 2025 Baseline (3 minutes)

Select **2025 Handshake**, **Walkthrough**, and run the default question.

Use these timeline events:

1. `mcp.initialize.request`: the client sends version, identity, and capabilities.
2. `mcp.initialize.response`: the server negotiates the protocol and issues `Mcp-Session-Id`.
3. `mcp.initialized.notification`: the client confirms initialization.
4. `mcp.tools_list.response`: the server supplies tool descriptions and JSON Schemas.
5. `mcp.tools_call.request`: the client returns the session ID on subsequent requests.

Say:

> This is a real HTTP exchange produced by the official SDK, not a diagram reconstructed after the fact. The selected event shows the captured headers and body.

Point out that one legacy Pod owns the protocol session. Do not imply that MCP tools themselves require one replica; the comparison is about this canonical stateful transport path.

## 3. Run the 2026 Stateless Path (3 minutes)

Select **2026 Stateless** and run the same question.

Show:

1. `server/discover` appears instead of `initialize` and the initialized notification.
2. No `Mcp-Session-Id` appears.
3. Every operational request includes `Mcp-Protocol-Version` and `Mcp-Method`.
4. `tools/call` also includes `Mcp-Name`.
5. The request `_meta` carries client and trace context.
6. The response identifies the Kubernetes Pod that handled the request.

Point to **Serving Pods**. A normal walkthrough commonly reaches two or three replicas because the demo opens fresh HTTP connections.

Say:

> Fresh connections make replica selection easy to see, but they are not required by MCP and they do not guarantee round-robin routing. The protocol claim is narrower: no session binds the next request to the replica that handled the previous one.

## 4. Explain the Harness and ReAct Loop (3 minutes)

Use the phase tabs in order:

- **Discover**: the SDK returns server-owned tool schemas; the harness registers them dynamically.
- **Reason**: the harness sends the question, prior observations, and schemas to the model.
- **Invoke**: the harness validates the proposal and calls `Client.call_tool`; the model never opens the network connection itself.
- **Observe**: the result is normalized and appended to model-visible state.
- **Decide**: the harness asks the model again until it returns an answer instead of another tool call.

Open `llm.request`, `llm.response`, `tool.validated`, `mcp.tools_call.request`, and `observation.appended` in sequence. Keep the selected-event pane visible while explaining each boundary.

Say:

> The LLM proposes intent. The harness owns control flow, validation, authorization boundaries, transport, retries, and termination. The MCP server owns discovery metadata and tool execution.

## 5. Connect Events to Jaeger (2 minutes)

Click **Open in Jaeger**.

Start at `agent.run`, then expand one `react.iteration` through `llm.reason`, `tool.dispatch`, MCP client send, MCP server receive, `mcp.tool`, and the Kubernetes API span.

Point out:

- one trace ID across the agent and MCP server
- separate process/service names
- serving Pod tags on server spans
- protocol version and MCP method attributes
- downstream Kubernetes API latency

Say:

> The timeline teaches logical control flow. Jaeger proves the distributed execution path and timing. They are two views of the same run, joined by the same trace ID.

## 6. Use the Real Local Model (2 minutes)

Select **Ollama / gemma4:12b** and run the stateless path.

While the model runs, open `llm.request` and identify the discovered tool schemas. After completion, show the model response, tool calls, observations, and final answer beside the original question.

Explain that deterministic mode is for reliable protocol rehearsal; Ollama mode demonstrates the same harness with a genuine local model decision.

## 7. Optional Failure/Scale Proof (2 minutes)

During an Ollama run, after discovery and before the first tool invocation, delete only the discovery-serving Pod as described in `RUNBOOK.md`.

Show that:

- the stateless Deployment remains available
- the next tool call is accepted by a compatible replica
- Kubernetes replaces the deleted Pod
- the trace still records the actual serving Pod

Do not perform this step on the legacy Pod or shared observability services during the presentation.

## 8. Close With Three Precise Takeaways

1. The protocol change removes handshake/session affinity; it does not remove application state.
2. Self-contained requests fit ordinary Kubernetes Services and replica replacement more naturally.
3. The agent harness remains the control plane for model decisions, tool validation, execution, and observability.

End on the comparison table, with the final answer visible beside the unchanged question.
