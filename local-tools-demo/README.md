# Local Tool Anatomy Demo

This demo shows how an ordinary function becomes an AI-usable tool. It runs
entirely on a laptop and deliberately excludes MCP, Kubernetes, and tracing.

The audience can see four separate concerns:

1. The ordinary code that performs the work.
2. The name, description, and JSON Schema shown to the model.
3. The explicit registry binding between that definition and an executor.
4. The harness lookup, validation, invocation, and observation flow.

## Components

```text
Python agent harness
  |-- local command: date
  |-- REST: http://127.0.0.1:8091
  `-- Ollama: http://127.0.0.1:11434
```

The two tools are:

- `get_current_time`: executes one fixed local `date` command.
- `get_service_details`: calls a separate localhost FastAPI service.

## Standalone Infographic

Open `tool-registry-explainer.html` directly in a browser for the visual
presentation about tool catalogs, execution bindings, implementation patterns,
request-specific filtering, and remote caches.

It is a self-contained local file. It does not require a web server, container,
or Kubernetes deployment.

## Prepare

From the repository root:

```bash
python3 -m venv local-tools-demo/.venv
source local-tools-demo/.venv/bin/activate
python -m pip install -r local-tools-demo/requirements.txt
```

Confirm that Ollama and the model are available:

```bash
ollama list
curl -s http://127.0.0.1:11434/api/tags
```

The default model is `gemma4:12b`.

## Run

Use two terminals. Activate the same virtual environment in both.

Terminal 1 - start the REST service:

```bash
source local-tools-demo/.venv/bin/activate
python local-tools-demo/api_server.py
```

Optional API checks:

```bash
curl -s http://127.0.0.1:8091/health
curl -s http://127.0.0.1:8091/services/payments
```

Terminal 2 - run the local agent:

```bash
source local-tools-demo/.venv/bin/activate
python local-tools-demo/demo.py
```

The default question is:

```text
What is the current time in America/Chicago, and what are the ownership,
version, and health details for the payments service?
```

Supply a different supported request as the positional argument:

```bash
python local-tools-demo/demo.py \
  "What time is it in UTC, and what is the status of the shipping service?"
```

## What the Terminal Shows

The output is intentionally verbose and identifies:

```text
[HARNESS] REGISTERED TOOLS
[MODEL] MODEL REQUEST
[MODEL] MODEL RESPONSE
[HARNESS] REGISTRY LOOKUP
[HARNESS] EXECUTOR RESOLVED
[HARNESS] ARGUMENT VALIDATION
[TOOL] EXECUTOR INVOCATION
[TOOL] TOOL RESULT
[HARNESS] TOOL OBSERVATION ADDED TO MESSAGE HISTORY
[MODEL] FINAL ANSWER
```

Section headers are color coded for quick scanning:

- Cyan: harness routing and validation.
- Magenta: model requests and responses.
- Yellow: tool execution and results.

Set `NO_COLOR=1` to disable terminal colors.

The `REGISTERED TOOLS` section shows the distinction central to the demo:

```text
model_sees
  -> name
  -> description
  -> input JSON Schema

harness_keeps
  -> executor
  -> execution kind
  -> command or HTTP target
```

## Presenter Walkthrough

### 1. Show the tool contract

Open `tool_contract.py`.

Explain that `ToolDefinition` is model-visible while `RegisteredTool` also
contains the executor that remains inside the harness. Then show the
`ToolRegistry` name-to-executor lookup.

### 2. Show the ordinary implementations

Open `tools.py`.

Start with `get_current_time` and `get_service_details`. These are ordinary
Python functions. Neither becomes available to the model merely because it
exists.

Then show `CURRENT_TIME_DEFINITION` and `SERVICE_DETAILS_DEFINITION`. Their
descriptions and JSON Schemas make the functions understandable and callable
by a model.

### 3. Show explicit registration

Open `demo.py` and show `build_registry`.

Each call to `registry.register` binds a definition to one executor. Point out
that this wiring is static application code.

### 4. Show the harness

Open `harness.py`.

Follow `AgentHarness.run` and `_invoke`:

```text
registry definitions -> Ollama request
model tool call       -> registry lookup
arguments             -> JSON Schema validation
registered executor   -> local command or REST call
result                -> role=tool observation
```

### 5. Run the demonstration

Keep `tools.py` visible while starting the run. Move to the terminal and
follow the printed payloads. The model proposes calls; the harness performs
every execution step.

### 6. Transition to MCP

End with the static wiring in `build_registry`:

- The harness owns both schemas.
- The harness owns the REST adapter.
- Adding or changing a tool requires changing this application.
- Another agent framework cannot directly reuse these registered definitions.

The MCP section can now introduce runtime discovery and protocol-based
invocation as a concrete response to this coupling.

## File Guide

| File | Purpose |
|---|---|
| `tool_contract.py` | Definition, runtime binding, and registry |
| `tools.py` | Tool schemas and executor functions |
| `api_server.py` | Deterministic REST service |
| `harness.py` | Ollama request and tool execution loop |
| `demo.py` | Explicit registration and runnable entry point |
