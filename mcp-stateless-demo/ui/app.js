const state = {
  events: [],
  selectedId: null,
  filter: "all",
  source: null,
  toolCalls: 0,
  autoFollow: true,
  servingPods: new Set(),
};

const eventTypes = [
  "run.queued", "run.started", "run.completed", "run.failed",
  "mcp.bootstrap.started", "mcp.bootstrap.completed",
  "mcp.initialize.request", "mcp.initialize.response",
  "mcp.initialized.notification", "mcp.initialized.ack",
  "mcp.server_discover.request", "mcp.server_discover.response",
  "mcp.tools_list.request", "mcp.tools_list.response",
  "mcp.tools_call.request", "mcp.tools_call.response", "mcp.tool.result",
  "mcp.wire.request", "mcp.wire.response", "registry.updated",
  "react.iteration.started", "react.decision", "llm.request", "llm.response",
  "tool.validated", "observation.appended",
];

const elements = {
  form: document.querySelector("#run-form"),
  button: document.querySelector("#run-button"),
  question: document.querySelector("#question"),
  answerView: document.querySelector("#answer-view"),
  answer: document.querySelector("#answer"),
  timeline: document.querySelector("#timeline"),
  runState: document.querySelector("#run-state"),
  payload: document.querySelector("#payload"),
  payloadType: document.querySelector("#payload-type"),
  registry: document.querySelector("#tool-registry"),
  registrySource: document.querySelector("#registry-source"),
  refresh: document.querySelector("#refresh-tools"),
  selectedProtocol: document.querySelector("#selected-protocol"),
  flowServer: document.querySelector("#flow-server"),
  facts: {
    run: document.querySelector("#fact-run"),
    trace: document.querySelector("#fact-trace"),
    version: document.querySelector("#fact-version"),
    session: document.querySelector("#fact-session"),
    iteration: document.querySelector("#fact-iteration"),
    tools: document.querySelector("#fact-tools"),
    pods: document.querySelector("#fact-pods"),
  },
  traceLink: document.querySelector("#trace-link"),
};

elements.form.addEventListener("submit", startRun);
elements.refresh.addEventListener("click", refreshTools);
document.querySelectorAll('input[name="protocol"]').forEach((input) => {
  input.addEventListener("change", () => {
    updateProtocolVisuals();
    loadTools();
  });
});
document.querySelectorAll(".phase-tab").forEach((button) => {
  button.addEventListener("click", () => {
    state.filter = button.dataset.phase;
    state.autoFollow = false;
    document.querySelectorAll(".phase-tab").forEach((item) => item.classList.toggle("active", item === button));
    renderTimeline({ preserveScroll: true });
  });
});

elements.timeline.addEventListener("scroll", () => {
  const distance = elements.timeline.scrollHeight - elements.timeline.scrollTop - elements.timeline.clientHeight;
  state.autoFollow = distance <= 24;
});

async function startRun(event) {
  event.preventDefault();
  closeSource();
  resetRun();
  const protocol = selectedProtocol();
  const mode = document.querySelector('input[name="mode"]:checked').value;
  elements.button.disabled = true;
  elements.runState.textContent = "Starting";
  elements.runState.dataset.state = "running";
  try {
    const response = await fetch("/api/runs", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ question: elements.question.value.trim(), protocol, mode }),
    });
    const run = await response.json();
    if (!response.ok) throw new Error(run.detail || `HTTP ${response.status}`);
    elements.facts.run.textContent = run.run_id;
    elements.facts.trace.textContent = run.trace_id;
    elements.traceLink.href = run.trace_url;
    elements.traceLink.classList.remove("disabled");
    subscribe(run.events_url, run.status_url);
  } catch (error) {
    failRun(error.message);
  }
}

function subscribe(eventsUrl, statusUrl) {
  const source = new EventSource(eventsUrl);
  state.source = source;
  eventTypes.forEach((type) => source.addEventListener(type, (event) => handleEvent(JSON.parse(event.data), statusUrl)));
  source.onerror = async () => {
    const response = await fetch(statusUrl).catch(() => null);
    if (!response || !response.ok) return;
    const run = await response.json();
    if (["completed", "failed", "cancelled"].includes(run.status)) finishRun(run);
  };
}

function handleEvent(event, statusUrl) {
  if (state.events.some((item) => item.id === event.id)) return;
  state.events.push(event);
  updateFactsFromEvent(event);
  if (event.type === "registry.updated") {
    renderTools({ tools: event.details.tools, source: event.details.source, protocol: event.details.protocol });
  }
  if (event.type === "run.started") {
    elements.runState.textContent = "Running";
    elements.runState.dataset.state = "running";
  }
  if (event.type === "run.completed" || event.type === "run.failed") {
    fetch(statusUrl).then((response) => response.json()).then(finishRun);
  }
  if (state.autoFollow || state.selectedId === null) {
    state.selectedId = event.id;
    showPayload(event);
  }
  renderTimeline({ preserveScroll: !state.autoFollow, scrollToLatest: state.autoFollow });
}

function updateFactsFromEvent(event) {
  const details = event.details || {};
  if (event.type === "react.iteration.started") {
    elements.facts.iteration.textContent = event.title.match(/\d+/)?.[0] || "0";
  }
  if (event.type === "mcp.tools_call.response") {
    state.toolCalls += 1;
    elements.facts.tools.textContent = String(state.toolCalls);
  }
  if (event.type === "mcp.bootstrap.completed") {
    elements.facts.version.textContent = details.negotiated_version || "-";
    elements.facts.session.textContent = details.session_id_observed ? "present" : "absent";
  }
  const responseHeaders = details.response?.headers || {};
  const sessionId = responseHeaders["mcp-session-id"];
  if (sessionId) {
    elements.facts.session.textContent = sessionId;
    elements.facts.session.title = sessionId;
  }
  const servingPod = details.serving_pod || responseHeaders["x-demo-serving-pod"];
  if (servingPod) {
    state.servingPods.add(servingPod);
    const pods = Array.from(state.servingPods);
    elements.facts.pods.textContent = pods.length === 1 ? pods[0] : `${pods.length} Pods`;
    elements.facts.pods.title = pods.join("\n");
  }
}

function renderTimeline({ preserveScroll = false, scrollToLatest = false } = {}) {
  const previousScrollTop = elements.timeline.scrollTop;
  const visible = state.events.filter((event) => state.filter === "all" || event.phase === state.filter);
  if (!visible.length) {
    elements.timeline.innerHTML = '<div class="empty-state"><strong>No matching events</strong><span>Choose another phase filter.</span></div>';
    return;
  }
  elements.timeline.innerHTML = visible.map((event) => `
    <article class="event-row ${event.id === state.selectedId ? "selected" : ""}" data-id="${event.id}" data-phase="${escapeHtml(event.phase)}">
      <time class="event-time">${formatTime(event.timestamp)}</time>
      <div class="event-track"><i class="event-dot"></i></div>
      <div class="event-content">
        <div class="event-title"><span>${escapeHtml(event.title)}</span><span class="event-type">${escapeHtml(event.type)}</span></div>
        <div class="event-summary">${escapeHtml(summarize(event))}</div>
      </div>
    </article>
  `).join("");
  elements.timeline.querySelectorAll(".event-row").forEach((row) => {
    row.addEventListener("click", () => {
      const selected = state.events.find((event) => event.id === Number(row.dataset.id));
      if (!selected) return;
      state.autoFollow = false;
      state.selectedId = selected.id;
      elements.timeline.querySelector(".event-row.selected")?.classList.remove("selected");
      row.classList.add("selected");
      showPayload(selected);
    });
  });
  if (scrollToLatest) elements.timeline.scrollTop = elements.timeline.scrollHeight;
  else if (preserveScroll) elements.timeline.scrollTop = previousScrollTop;
}

function showPayload(event) {
  elements.payloadType.textContent = `${event.type} / ${event.phase}`;
  elements.payload.innerHTML = highlightJson(event.details || {});
}

function summarize(event) {
  const details = event.details || {};
  switch (event.type) {
    case "run.queued":
      return `Waiting for the harness worker · ${protocolLabel(details.protocol)} · ${modeLabel(details.mode)}`;
    case "run.started":
      return `Harness started ${modeLabel(details.mode)} over the ${protocolLabel(details.protocol)}`;
    case "run.completed": {
      const podCount = details.serving_pods?.length || 0;
      return `${details.iterations || 0} model turns · ${details.tool_calls || 0} completed tool calls · ${podCount} serving ${podCount === 1 ? "Pod" : "Pods"}`;
    }
    case "run.failed":
      return `Harness stopped before completion · ${details.error || "unknown error"}`;
    case "mcp.bootstrap.started":
      return `${protocolLabel(details.protocol)} · ${details.connection_strategy || "opening the MCP client transport"}`;
    case "mcp.bootstrap.completed":
      return `${details.negotiated_version || "MCP version selected"} · ${details.bootstrap || "bootstrap"} complete · session ID ${details.session_id_observed ? "present" : "absent"}`;
    case "registry.updated":
      return `Harness registry now contains ${details.tools?.length || 0} server-owned tool schemas`;
    case "react.iteration.started": {
      const observations = details.observation_count || 0;
      return `${details.message_count || 0} model-visible messages · ${observations} tool ${observations === 1 ? "observation" : "observations"} at turn start`;
    }
    case "llm.request": {
      const target = details.provider === "ollama" ? "Ollama model API" : "deterministic driver (in process)";
      return `Harness → ${target} · ${details.request?.messages?.length || 0} messages + ${details.request?.tools?.length || 0} discovered tool schemas`;
    }
    case "llm.response":
      return details.tool
        ? `Model → harness · propose ${formatToolCall(details.tool, details.arguments)}`
        : "Model → harness · return the final answer with no tool call";
    case "tool.validated":
      return `Harness approved ${formatToolCall(details.tool, details.arguments)} against the server-owned schema`;
    case "mcp.tool.result":
      return details.is_error
        ? `MCP SDK decoded the ${details.tool || "tool"} response · tool reported an error`
        : `Harness selected structuredContent and prepared the ${details.tool || "tool"} model observation`;
    case "observation.appended":
      return `Harness appended the ${details.tool || "tool"} result as the next model-visible tool message`;
    case "react.decision":
      return details.decision === "continue"
        ? "Continue the ReAct loop · call the model with the new observation"
        : "Stop the ReAct loop · model returned the final answer";
    default:
      break;
  }

  const isMcpRequest = event.type.startsWith("mcp.")
    && (event.type.endsWith(".request") || event.type === "mcp.initialized.notification");
  if (isMcpRequest) return summarizeMcpRequest(details);

  const isMcpResponse = event.type.startsWith("mcp.")
    && (event.type.endsWith(".response") || event.type === "mcp.initialized.ack");
  if (isMcpResponse) return summarizeMcpResponse(details);

  return event.title;
}

function summarizeMcpRequest(details) {
  const request = details.request || {};
  const body = request.body || {};
  const method = body.method || details.mcp_method || "unknown method";
  const call = method === "tools/call" ? ` · ${formatToolCall(body.params?.name, body.params?.arguments)}` : "";
  return `${request.method || "POST"} /mcp · ${method}${call} → MCP server`;
}

function summarizeMcpResponse(details) {
  const method = details.mcp_method || "MCP request";
  const status = details.response?.status_code || "-";
  const source = details.serving_pod || "MCP server";
  return `${method} response ← ${source} · HTTP ${status}`;
}

function formatToolCall(tool, argumentsValue) {
  const name = tool || "unknown_tool";
  const serialized = JSON.stringify(argumentsValue || {});
  return `${name}(${serialized.length > 64 ? `${serialized.slice(0, 61)}...` : serialized})`;
}

function protocolLabel(protocol) {
  return protocol === "legacy" ? "2025 handshake path" : "2026 stateless path";
}

function modeLabel(mode) {
  return mode === "ollama" ? "Ollama reasoning" : "deterministic walkthrough";
}

async function loadTools() {
  const protocol = selectedProtocol();
  const response = await fetch(`/api/tools?protocol=${encodeURIComponent(protocol)}`).catch(() => null);
  if (response?.ok) renderTools(await response.json());
}

async function refreshTools() {
  const protocol = selectedProtocol();
  elements.refresh.disabled = true;
  elements.refresh.textContent = "Discovering...";
  try {
    const response = await fetch("/api/discovery/refresh", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ protocol }),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Discovery failed");
    renderTools(data);
  } catch (error) {
    elements.registrySource.textContent = error.message;
  } finally {
    elements.refresh.disabled = false;
    elements.refresh.textContent = "Refresh tools/list";
  }
}

function renderTools(data) {
  const tools = data.tools || [];
  const label = data.protocol === "legacy" ? "2025 Handshake" : "2026 Stateless";
  elements.registrySource.textContent = tools.length ? `${label} source: ${data.source}` : `${label}: run or refresh discovery`;
  elements.registry.innerHTML = tools.map((tool) => `
    <tr>
      <td><strong class="tool-name">${escapeHtml(tool.name)}</strong><span class="tool-description">${escapeHtml(tool.description)}</span></td>
      <td><span class="owner-tag">${escapeHtml(tool.owner || "MCP server")}</span></td>
      <td><span class="schema-code">${escapeHtml(JSON.stringify(tool.parameters))}</span></td>
      <td><span class="schema-code">${escapeHtml(tool.agent_executor || "Client.call_tool(name, arguments)")}</span></td>
    </tr>
  `).join("");
}

async function loadSystem() {
  const response = await fetch("/api/system").catch(() => null);
  if (!response?.ok) return;
  const data = await response.json();
  Object.entries(data.checks || {}).forEach(([name, value]) => {
    const dot = document.querySelector(`[data-service="${name}"] .status-dot`);
    if (!dot) return;
    dot.classList.toggle("up", value === "up");
    dot.classList.toggle("down", value !== "up");
    dot.closest("[data-service]")?.setAttribute("title", `${name}: ${value}`);
  });
}

function finishRun(run) {
  closeSource();
  elements.button.disabled = false;
  elements.runState.textContent = run.status;
  elements.runState.dataset.state = run.status;
  if (run.negotiated_version) elements.facts.version.textContent = run.negotiated_version;
  if (run.serving_pods?.length) {
    elements.facts.pods.textContent = run.serving_pods.length === 1 ? run.serving_pods[0] : `${run.serving_pods.length} Pods`;
    elements.facts.pods.title = run.serving_pods.join("\n");
  }
  if (run.answer) {
    elements.answer.textContent = run.answer;
    elements.answerView.classList.remove("pending");
  }
  if (run.error) showPayload({ type: "run.failed", phase: "run", details: { error: run.error, trace_id: run.trace_id } });
}

function failRun(message) {
  elements.button.disabled = false;
  elements.runState.textContent = "Failed";
  elements.runState.dataset.state = "failed";
  elements.payloadType.textContent = "client.error";
  elements.payload.innerHTML = highlightJson({ error: message });
}

function resetRun() {
  state.events = [];
  state.selectedId = null;
  state.toolCalls = 0;
  state.autoFollow = true;
  state.servingPods = new Set();
  elements.timeline.innerHTML = '<div class="empty-state"><strong>Starting run</strong><span>Opening the live event stream.</span></div>';
  elements.payload.textContent = "{}";
  elements.payloadType.textContent = "-";
  elements.answer.textContent = "Running the selected protocol path...";
  elements.answerView.classList.add("pending");
  elements.facts.run.textContent = "-";
  elements.facts.trace.textContent = "-";
  elements.facts.version.textContent = "-";
  elements.facts.session.textContent = "-";
  elements.facts.session.title = "";
  elements.facts.iteration.textContent = "0";
  elements.facts.tools.textContent = "0";
  elements.facts.pods.textContent = "-";
  elements.facts.pods.title = "";
  elements.traceLink.href = "#";
  elements.traceLink.classList.add("disabled");
}

function updateProtocolVisuals() {
  const protocol = selectedProtocol();
  const legacy = protocol === "legacy";
  elements.selectedProtocol.textContent = `Selected: ${legacy ? "2025 Handshake" : "2026 Stateless"}`;
  document.querySelectorAll("[data-column]").forEach((cell) => cell.classList.toggle("active-column", cell.dataset.column === protocol));
  elements.flowServer.innerHTML = legacy
    ? "<strong>1 legacy Pod</strong><span>initialize + session-bound tools/*</span>"
    : "<strong>3 stateless Pods</strong><span>server/discover + sessionless tools/*</span>";
}

function selectedProtocol() {
  return document.querySelector('input[name="protocol"]:checked').value;
}

function closeSource() {
  if (state.source) state.source.close();
  state.source = null;
}

function formatTime(timestamp) {
  return new Date(timestamp * 1000).toLocaleTimeString([], { hour12: false, minute: "2-digit", second: "2-digit" });
}

function shortValue(value) {
  const text = typeof value === "string" ? value : JSON.stringify(value);
  return text.length > 72 ? `${text.slice(0, 69)}...` : text;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>\"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[character]));
}

// Strings are matched first so that digits, `true`, or `:` inside a string value are
// consumed as part of it. A string followed by a colon is an object key.
const JSON_TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;

function highlightJson(value) {
  // Quotes are left unescaped: the tokenizer needs them, and they are inert inside
  // element content. Only the characters that could open a tag are escaped.
  const escaped = JSON.stringify(value ?? {}, null, 2)
    .replace(/[&<>]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[character]));
  return escaped.replace(JSON_TOKEN, (match, string, colon, literal, number) => {
    if (string) {
      return colon
        ? `<span class="json-key">${string}</span>${colon}`
        : `<span class="json-string">${string}</span>`;
    }
    if (literal) return `<span class="json-${literal === "null" ? "null" : "boolean"}">${literal}</span>`;
    return `<span class="json-number">${number}</span>`;
  });
}

updateProtocolVisuals();
loadTools();
loadSystem();
setInterval(loadSystem, 15000);
