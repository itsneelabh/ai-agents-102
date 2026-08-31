# Instructions for Coding Agents

## Primary Goal

Help users set up and consume this presentation-oriented MCP lab. The default
experience is the **MCP Protocol Evolution Lab**, which compares the canonical
MCP `2025-11-25` handshake/session flow with the sessionless `2026-07-28`
protocol while keeping the question, ReAct harness, tools, Kubernetes API, and
telemetry backend constant.

Read `README.md` before operating the demo. Use `docs/PRESENTATION.md` for the
full talk track and recovery notes. The root workflow in `scripts/demo.py` is the
supported public setup path; component runbooks are deeper maintainer references.

## Set Up the Demo

The user is responsible for installing and starting host prerequisites:

- Python 3.11 or newer
- Docker (tested) or a kind-compatible Podman setup (untested compatibility path)
- kind
- kubectl
- network access on the first run for images and Python packages

Ollama and `gemma4:12b` are optional. Never install or configure any of these
tools for the user. The deterministic Walkthrough path does not need Ollama.

From the repository root, use this sequence:

```bash
# 1. Check prerequisites without installing or changing anything
python3 scripts/demo.py check

# 2. Create or update the helper-managed mcp-demo kind cluster
python3 scripts/demo.py up

# 3. Verify all browser endpoints, both protocol paths, and both Jaeger traces
python3 scripts/demo.py smoke-test
```

`up` builds four local application images, loads them into kind, applies the
combined no-ingress Kubernetes overlay, and waits for all workloads. Setup is
ready for presentation only after `smoke-test` ends with:

```text
The deterministic presentation path is ready.
```

If `check` fails, report the missing or stopped prerequisite and let the user fix
it. Do not substitute an installer. Ports `8080`, `8081`, `8082`, and `16686`
must be free when the default cluster does not already exist.

## Give the User These Links

After setup succeeds, always surface the relevant browser links instead of
making the user find them in command output:

| Surface | Friendly URL | Direct fallback |
|---|---|---|
| Default MCP Protocol Evolution demo | <http://mcp-scale.localtest.me:8080> | <http://127.0.0.1:8080> |
| Interactive **Why MCP?** presentation | <http://mcp-scale.localtest.me:8080/static/mcp-problem.html> | <http://127.0.0.1:8080/static/mcp-problem.html> |
| Tool Calling Basics | <http://tool-calling.localtest.me:8081> | <http://127.0.0.1:8081> |
| MCP Reuse | <http://mcp-ops.localtest.me:8082> | <http://127.0.0.1:8082> |
| Jaeger traces | <http://jaeger.localtest.me:16686> | <http://127.0.0.1:16686> |

`localtest.me` normally resolves to `127.0.0.1`. If it is blocked or cannot
resolve, try the direct fallback before diagnosing the application as down.

## How to Consume the Presentation

Use deterministic **Walkthrough** mode first so the presentation does not depend
on model latency or model-output variability.

1. Open the **Why MCP?** presentation. Explain the progression from custom
   host-to-tool adapters to a shared MCP boundary, server-owned discovery, and
   generic invocation.
2. Open the default MCP Protocol Evolution demo. The Ollama status may be
   unavailable; that is expected and does not affect Walkthrough mode.
3. Under **Protocol path**, select **2025 Handshake**. Under **Model path**,
   select **Walkthrough**. Keep the default operations question and click
   **Run comparison path**.
4. Wait for the run to complete. Inspect the Final answer, Run inspector,
   Execution timeline, Selected event payload, and Runtime registry. Show the
   negotiated version `2025-11-25`, the issued `Mcp-Session-Id`, the
   initialize/initialized sequence, `tools/list`, validated tool calls, and the
   single legacy serving Pod. Use **Open in Jaeger** to inspect its trace.
5. Under **Protocol path**, select **2026 Stateless** while keeping
   **Walkthrough** and the exact same question. Click **Run comparison path**.
6. Show `server/discover`, negotiated version `2026-07-28`, the absence of an
   MCP session ID, self-contained request context, the same two discovered tool
   contracts, and the Serving Pods field. Multiple stateless Pods may appear,
   but Kubernetes does not guarantee that every request reaches a different Pod.
7. Open the second run in Jaeger and compare the legacy `ops-mcp-legacy` spans
   with the stateless `ops-mcp-stateless` spans and their Kubernetes client spans.

The model proposes tool names and JSON arguments. The application harness still
owns schema validation, MCP dispatch, observation state, continuation decisions,
credentials, and backend execution. MCP standardizes discovery and invocation;
it does not replace the model or the agent loop.

For a longer workshop, use **Tool Calling Basics** to contrast in-process Python
and REST-backed tools, then use **MCP Reuse** to show canonical MCP discovery and
invocation without the protocol-version comparison. These are supporting demos,
not the default experience.

Use Ollama only when `check` reports that Ollama is reachable and `gemma4:12b` is
installed. Then select **2026 Stateless** and **Ollama** as the separate protocol
and model choices. If it is unavailable or slow, return to Walkthrough mode.

## Status, Recovery, and Cleanup

```bash
# Inspect workloads and service URLs without changing the cluster
python3 scripts/demo.py status

# Rebuild images, reapply resources, restart local workloads, and await readiness
python3 scripts/demo.py up

# Re-run the deterministic end-to-end verification
python3 scripts/demo.py smoke-test

# Delete the helper-managed disposable cluster after the workshop
python3 scripts/demo.py down
```

Use `scripts/demo.py` rather than arbitrary Kubernetes commands for the combined
environment. The helper refuses to alter or delete an existing cluster named
`mcp-demo` unless it carries the repository's managed-cluster marker. Do not use
`down --force` without explicit approval and independent verification of the
target. Run teardown only when requested or clearly included in the task.

## Repository Guardrails

- Preserve the `mcp-scale` UI as the default look and feel.
- Do not add GitHub Actions or another CI system unless explicitly requested.
- The repository is intentionally unlicensed; do not add a license or call it
  open source unless explicitly requested.
- Do not commit, push, publish, or modify remote state unless explicitly asked.
- Preserve unrelated user changes.
- Keep setup commands and URLs synchronized across `AGENTS.md`, `README.md`,
  `docs/PRESENTATION.md`, and `scripts/demo.py`.

For documentation-only changes, run `git diff --check` and verify all referenced
commands, paths, labels, and URLs. For Python or orchestration changes, run
`python3 scripts/demo.py verify`. For deployment or UI integration changes, also
run `up` and `smoke-test` when the existing prerequisites are available. Never
claim a live route was tested when only files or manifests were inspected.
