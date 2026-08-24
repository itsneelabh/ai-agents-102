# Observability Talk Track

The demo produces one trace for one agent task. Read it from the root span downward.

## 1. The Harness Owns The Loop

`agent.run` starts the task. Under it, each `react.iteration` is one cycle:

1. `llm.reason`: ask the model what to do next.
2. `tool.dispatch`: validate and run the selected tool.
3. `react.observe`: append the tool result to the message state.
4. `react.decide`: continue or stop.

This is the universal loop from the orchestration paper: Reason, Act, Observe, Decide.

## 2. The LLM Is A Remote Boundary

In deterministic rehearsal mode, the mock LLM provider is local but still called over HTTP:

- `llm.reason` is the client span in the agent process.
- `POST /v1/chat/completions` is the server span in the mock model provider.

In live Ollama mode:

- `llm.reason` is the client span in the agent process.
- `POST /api/chat` is the server span in the local instrumented Ollama proxy.
- `HTTP POST Ollama /api/chat` is the proxy's client span to the real Ollama process at `OLLAMA_BASE_URL`.

The proxy exists only for observability. It keeps the trace educational even when the Ollama process itself is not exporting spans into this demo.

That boundary makes it easy to explain that the model chooses actions, but the agent harness runs tools.

## 3. Three Tool Shapes

Internal tool:

- `tool.internal catalog_lookup`
- No network boundary.
- Useful for private code, local transforms, rules, and fast deterministic logic.

API tool:

- `tool.api shipping_quote`
- `HTTP POST /v1/shipping/quote`
- `POST /v1/shipping/quote`
- Trace context crosses via the W3C `traceparent` HTTP header.

MCP tool:

- `tool.mcp policy_check`
- `mcp.client tools/call policy_check`
- `mcp.server tools/call policy_check`
- Trace context crosses via JSON-RPC `_meta.traceparent`.

## 4. What Managers Should Notice

The tool boundary decides operational ownership:

- Internal tools fail inside your agent process.
- API tools depend on HTTP service reliability, auth, latency, and rate limits.
- MCP tools add a protocol boundary and tool discovery, which improves portability.

Good agent observability must show all three boundaries without flattening them into a single "LLM request."
