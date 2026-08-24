# Local Tool Anatomy Demo Plan

Status: Approved for implementation
Audience: Developers and software architects who completed AI Agents 101
Runtime: Local Python processes and local Ollama `gemma4:12b`

## 1. Purpose

This demo explains what an AI-agent tool looks like before introducing MCP.
It starts after the model-facing function-calling concepts covered in AI Agents
101 and focuses on the harness-side mechanics:

1. How a tool is declared.
2. Which fields make an ordinary function usable by an LLM.
3. How a tool definition is registered with an executable implementation.
4. How the harness resolves, validates, and invokes a requested tool.
5. How the result becomes a tool observation for the next model request.

The code is a teaching artifact. It favors explicit data structures and a
linear control flow over framework abstractions.

## 2. Scope

The demo contains two tools:

| Tool | Model-facing purpose | Runtime execution |
|---|---|---|
| `get_current_time` | Get the current time in a supported timezone | Execute the local `date` command |
| `get_service_details` | Get details for a named application service | Call a separate REST API over localhost HTTP |

All components run on the presenter's laptop:

```text
Terminal 1: FastAPI service-details API
Terminal 2: Python agent harness
             |-- HTTP -> local Ollama gemma4:12b
             |-- subprocess -> date
             `-- HTTP -> service-details API
```

The REST service is remote from the agent process but remains local to the
laptop. This creates a real process and HTTP boundary without introducing an
internet or Kubernetes dependency.

## 3. Non-Goals

This demo will not include:

- MCP.
- Kubernetes or containers.
- OpenTelemetry, Jaeger, metrics, or structured logging.
- An agent framework such as LangChain or ADK.
- Decorator-based schema generation.
- OpenAPI-to-tool generation.
- A generic shell-command tool.
- Production-grade retries, authorization, persistence, or policy controls.

Those concerns either obscure the mechanics being taught or belong in the
subsequent MCP and observability demonstrations.

## 4. Teaching Model

An ordinary function is not automatically an AI tool. The harness needs two
different kinds of information.

### 4.1 Model-visible definition

```text
ToolDefinition
  name
  description
  input_schema
```

This is converted into Ollama's function-calling `tools` format. The model
does not receive the function object, command, URL, credentials, or runtime
configuration.

### 4.2 Harness-only execution binding

```text
RegisteredTool
  definition
  executor
  execution_kind
  target
```

The executor is the callable that the harness invokes. `execution_kind` and
`target` make the local-command and REST boundaries easy to identify during
the walkthrough.

### 4.3 Registry

```text
ToolRegistry
  register(tool)
  definitions_for_model()
  resolve(name)
  registered_tools()
```

The registry performs duplicate-name checks and name lookup. The harness
performs JSON Schema validation so that its responsibility remains visible in
the main execution path.

## 5. Source Layout

The implementation is isolated from the existing demos:

```text
local-tools-demo/
  README.md
  requirements.txt
  tool_contract.py
  tools.py
  api_server.py
  harness.py
  demo.py
```

### `tool_contract.py`

- Defines `ToolDefinition`, `RegisteredTool`, and `ToolRegistry`.
- Converts definitions into Ollama's tool schema.
- Contains no Ollama, HTTP, subprocess, or presentation logic.

### `tools.py`

- Declares the two model-visible tool definitions.
- Implements the two executor functions.
- Keeps each executor narrowly scoped.
- Does not register tools or run the agent.

### `api_server.py`

- Runs a small FastAPI service on localhost.
- Exposes `GET /health`.
- Exposes `GET /services/{service_name}`.
- Returns deterministic data for `orders`, `payments`, and `shipping`.

### `harness.py`

- Builds model requests from the registry.
- Calls Ollama's `/api/chat` endpoint.
- Reads structured tool calls from the model response.
- Resolves tool names through the registry.
- Validates arguments with JSON Schema.
- Invokes the selected executor.
- Appends a `role=tool` observation to message history.
- Repeats until the model returns a final answer.
- Prints each stage and its payload for the audience.

### `demo.py`

- Parses local endpoint and model arguments.
- Explicitly registers both tools.
- Prints the model-visible and harness-only sides of each registration.
- Starts the harness with a default question or a presenter-provided question.

## 6. Tool Definitions

### 6.1 `get_current_time`

Input:

```json
{
  "type": "object",
  "properties": {
    "timezone": {
      "type": "string",
      "enum": ["UTC", "America/Chicago", "America/New_York"]
    }
  },
  "required": ["timezone"],
  "additionalProperties": false
}
```

The executor passes the validated timezone through the `TZ` environment
variable and runs a fixed `date` argument list. The model cannot provide a
command or arbitrary command-line arguments.

### 6.2 `get_service_details`

Input:

```json
{
  "type": "object",
  "properties": {
    "service_name": {
      "type": "string",
      "enum": ["orders", "payments", "shipping"]
    }
  },
  "required": ["service_name"],
  "additionalProperties": false
}
```

The executor maps the validated name to:

```text
GET http://127.0.0.1:8091/services/{service_name}
```

It owns the HTTP request and response handling. The model sees neither the URL
nor the HTTP client.

## 7. Runtime Sequence

```text
demo.py explicitly registers both tools
  -> registry produces model-facing definitions
  -> harness sends messages and definitions to Ollama
  -> model returns tool name and JSON arguments
  -> harness resolves the name in the registry
  -> harness validates arguments against the registered schema
  -> harness invokes the bound executor
  -> executor runs local command or REST request
  -> harness receives a structured result
  -> harness appends a tool observation
  -> harness calls Ollama again
  -> model requests another tool or returns the final answer
```

## 8. Presenter Output

The terminal output will identify each boundary:

```text
REGISTER TOOLS
MODEL-VISIBLE DEFINITIONS
MODEL REQUEST
MODEL RESPONSE
REGISTRY LOOKUP
ARGUMENT VALIDATION
EXECUTOR INVOCATION
TOOL RESULT
TOOL OBSERVATION
FINAL ANSWER
```

Payloads will be pretty-printed JSON. The output will not expose chain of
thought or claim to show hidden model reasoning.

## 9. Presentation Walkthrough

1. Open `tools.py` and show the ordinary executor functions.
2. Show the `ToolDefinition` objects next to those functions.
3. Open `demo.py` and show the explicit registration calls.
4. Open `tool_contract.py` and explain what the model sees versus what the
   harness retains.
5. Start the REST service.
6. Run the default question through Ollama.
7. Follow the printed registry lookup, validation, invocation, and observation.
8. End on the limitation: every definition and executor is statically wired
   into this specific harness.
9. Transition to the MCP presentation, where definitions are discovered and
   invocation uses a reusable protocol client.

## 10. Implementation Steps

1. Add the isolated source directory and dependency file.
2. Implement the tool contract and registry.
3. Implement both tool definitions and executors.
4. Implement the deterministic REST service.
5. Implement the Ollama client and agent harness.
6. Implement explicit registration and presenter output.
7. Add run and walkthrough documentation.
8. Start the REST service and verify its endpoints.
9. Verify local Ollama and the `gemma4:12b` model.
10. Run the default question and confirm both tools are invoked before the
    final answer.

## 11. Acceptance Criteria

- The demo runs without Kubernetes, MCP, or the existing application.
- The source does not import from `src/tool_calling_demo`.
- Tool definitions and executor bindings are visibly separate.
- Both tools are registered through the same registry API.
- The Ollama request contains both registered definitions.
- The harness validates model-provided arguments before invocation.
- The local tool runs only the fixed `date` command.
- The REST tool calls the separate localhost API.
- Tool results are returned to Ollama as tool observations.
- `gemma4:12b` produces a final answer using both tools.
- The README provides a short, repeatable presenter walkthrough.
