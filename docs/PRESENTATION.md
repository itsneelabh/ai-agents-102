# Presentation Guide

This guide covers the recommended public walkthrough. It uses the deterministic modes first so the presentation does not depend on model latency or output variability.

## Before the Session

From the repository root:

```bash
python3 scripts/demo.py doctor
python3 scripts/demo.py up
python3 scripts/demo.py smoke-test
```

Keep these tabs open:

1. Tool Calling Basics: <http://127.0.0.1:8080>
2. MCP Operations: <http://127.0.0.1:8081>
3. Jaeger: <http://127.0.0.1:16686>

Use deterministic mode for the guaranteed path. Treat Ollama as an optional repeat of the same architecture.

## Suggested Agenda

| Segment | Time | Question answered |
|---|---:|---|
| Frame the problem | 2 min | What does a model do when it “calls” a tool? |
| Tool Calling Basics | 8 min | How does a harness turn a proposal into Python or REST execution? |
| Kubernetes Operations MCP | 10 min | How does MCP move schemas and invocation ownership to a reusable server? |
| Trace comparison | 3 min | How do we prove where execution occurred? |
| Optional Ollama repeat | 3–5 min | Does the same harness work with a real local model? |

The Local Tool Anatomy and Stateless MCP labs are useful optional modules but are not required for the core presentation.

## 1. Frame the Boundary

Start with this distinction:

> The model proposes a tool name and JSON arguments. The application harness validates that proposal, chooses an executor, performs the work, stores the observation, and decides whether to call the model again.

Do not describe the model as directly executing Python, opening HTTP connections, or accessing Kubernetes credentials.

## 2. Tool Calling Basics

Open <http://127.0.0.1:8080>, keep **Mock** selected, and run the default shipping question.

Follow these events in order:

1. `llm.request`: show the messages and two model-visible tool schemas.
2. `llm.response`: show the structured `catalog_lookup` proposal.
3. `tool.validated`: point out that schema validation belongs to the harness.
4. `tool.execution.completed`: show the in-process catalog result.
5. `react.observation`: show the result appended to message state.
6. Repeat for `shipping_quote` and open the REST request/response events.
7. Open the final answer, then follow its trace link into Jaeger.

Key contrast:

```text
catalog_lookup
  -> same process
  -> no server span

shipping_quote
  -> HTTP client span
  -> separate shipping-api server span
```

Close this segment with the integration cost: the harness owns each REST tool's schema, endpoint adapter, validation, and response mapping.

## 3. Kubernetes Operations MCP

Open <http://127.0.0.1:8081>, keep **Protocol walkthrough** selected, and run the default namespace inspection.

Follow these events:

1. `initialize`: the generic SDK client negotiates capabilities.
2. `tools/list`: the server returns names, descriptions, and JSON Schemas.
3. `registry.updated`: the harness stores the discovered definitions.
4. `llm.request`: the same discovered schemas are sent to the model boundary.
5. `tool.validated`: arguments are checked against the server-supplied schema.
6. `tools/call`: the generic MCP client invokes the selected name and arguments.
7. `observation.appended`: the structured content enters the next ReAct iteration.
8. Open the run in Jaeger.

Suggested explanation:

> The harness still owns orchestration. MCP standardizes how it discovers and invokes capabilities, so the agent does not need a Kubernetes-specific schema or HTTP adapter for every operation.

The important trace chain is:

```text
agent.run
  -> mcp.discovery
     -> initialize
     -> tools/list
  -> react.iteration
     -> llm.reason
     -> tool.dispatch
        -> MCP tools/call
           -> mcp.tool
              -> Kubernetes API client span
```

## 4. Compare the Traces

Use Jaeger to reinforce three points:

- Internal function execution ends inside the agent service.
- REST execution crosses into the shipping service.
- MCP execution crosses into a generic MCP server, which then calls Kubernetes.

The timeline teaches logical orchestration. Jaeger proves the process and network boundaries using the same trace ID.

## 5. Optional Ollama Repeat

Only use this section when `python3 scripts/demo.py doctor` reports that Ollama and `gemma4:12b` are ready.

Repeat one scenario with **Ollama** selected. Show that the provider response now contains the native local-model tool proposal while validation, dispatch, observation, and telemetry remain harness responsibilities.

If Ollama is slow or unavailable, return to deterministic mode. This changes the tool-selection source, not the architecture being taught.

## Optional Modules

### Local Tool Anatomy

Use [the local walkthrough](../local-tools-demo/README.md) before the browser demos when the audience needs a code-first explanation of definitions, registry bindings, and executors.

### Stateless MCP Evolution

Use [the isolated protocol lab](../mcp-stateless-demo/README.md) for an advanced session comparing the stateful `2025-11-25` lifecycle with the sessionless `2026-07-28` lifecycle and a three-replica Kubernetes deployment.

## Recovery During a Presentation

Check status without changing the cluster:

```bash
python3 scripts/demo.py status
```

Reapply and wait for the applications without recreating an existing cluster:

```bash
python3 scripts/demo.py up
```

If the real model path fails, use deterministic mode. If Jaeger is temporarily unavailable, the browser timeline still demonstrates the complete logical flow.

Detailed failure checks are in [Tool Calling runbook](KIND_JAEGER.md) and [MCP Operations runbook](MCP_OPS_RUNBOOK.md). Those documents retain the original ingress hostnames; substitute the localhost URLs from the root README when using the minimal setup.

## Teardown

After the workshop:

```bash
python3 scripts/demo.py down
```

This deletes only the kind cluster named by `DEMO_CLUSTER_NAME`, which defaults to `mcp-demo`.
