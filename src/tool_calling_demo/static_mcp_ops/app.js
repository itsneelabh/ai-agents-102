const state = {
  events: [],
  selectedId: null,
  filter: "all",
  source: null,
  toolCalls: 0,
  autoFollow: true,
};

const eventTypes = [
  "run.queued", "run.started", "run.completed", "run.failed",
  "mcp.connect.request", "mcp.wire.request", "mcp.wire.response",
  "mcp.initialize.response", "mcp.tools_list.response", "registry.updated",
  "react.iteration.started", "react.decision", "llm.request", "llm.response",
  "tool.validated", "mcp.tools_call.response", "observation.appended",
];

const elements = {
  form: document.querySelector("#run-form"),
  button: document.querySelector("#run-button"),
  question: document.querySelector("#question"),
  timeline: document.querySelector("#timeline"),
  runState: document.querySelector("#run-state"),
  payload: document.querySelector("#payload"),
  payloadType: document.querySelector("#payload-type"),
  answerView: document.querySelector("#answer-view"),
  answer: document.querySelector("#answer"),
  registry: document.querySelector("#tool-registry"),
  registrySource: document.querySelector("#registry-source"),
  refresh: document.querySelector("#refresh-tools"),
  facts: {
    run: document.querySelector("#fact-run"),
    trace: document.querySelector("#fact-trace"),
    mode: document.querySelector("#fact-mode"),
    iteration: document.querySelector("#fact-iteration"),
    tools: document.querySelector("#fact-tools"),
    phase: document.querySelector("#fact-phase"),
  },
  traceLink: document.querySelector("#trace-link"),
};

elements.form.addEventListener("submit", startRun);
elements.refresh.addEventListener("click", refreshTools);
document.querySelectorAll(".phase-tab").forEach((button) => {
  button.addEventListener("click", () => {
    state.filter = button.dataset.phase;
    state.autoFollow = false;
    document.querySelectorAll(".phase-tab").forEach((item) => item.classList.toggle("active", item === button));
    renderTimeline();
  });
});

elements.timeline.addEventListener("scroll", () => {
  const distanceFromBottom = elements.timeline.scrollHeight - elements.timeline.scrollTop - elements.timeline.clientHeight;
  state.autoFollow = distanceFromBottom <= 24;
});

async function startRun(event) {
  event.preventDefault();
  closeSource();
  resetRun();
  const mode = document.querySelector('input[name="mode"]:checked').value;
  elements.button.disabled = true;
  elements.runState.textContent = "Starting";
  elements.runState.dataset.state = "running";
  try {
    const response = await fetch("/api/runs", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ question: elements.question.value.trim(), mode }),
    });
    const run = await response.json();
    if (!response.ok) throw new Error(run.detail || `HTTP ${response.status}`);
    elements.facts.run.textContent = run.run_id;
    elements.facts.trace.textContent = run.trace_id;
    elements.facts.mode.textContent = mode;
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
  if (event.type === "react.iteration.started") elements.facts.iteration.textContent = event.title.match(/\d+/)?.[0] || "0";
  if (event.type === "mcp.tools_call.response") {
    state.toolCalls += 1;
    elements.facts.tools.textContent = String(state.toolCalls);
  }
  elements.facts.phase.textContent = event.phase;
  if (event.type === "registry.updated") {
    renderTools({ tools: event.details.tools, source: event.details.source, discovered_at: event.timestamp });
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
  if (scrollToLatest) {
    elements.timeline.scrollTop = elements.timeline.scrollHeight;
  } else if (preserveScroll) {
    elements.timeline.scrollTop = previousScrollTop;
  }
}

function showPayload(event) {
  elements.payloadType.textContent = `${event.type} / ${event.phase}`;
  elements.payload.textContent = JSON.stringify(event.details, null, 2);
}

function summarize(event) {
  const details = event.details || {};
  if (event.type === "mcp.wire.request") return `${details.request?.method || "POST"} ${details.request?.body?.method || "MCP"}`;
  if (event.type === "mcp.wire.response") return `${details.request_method || "MCP"} / HTTP ${details.response?.status_code || "-"}`;
  if (event.type === "llm.request") return `${details.request?.tools?.length || 0} schemas from tools/list`;
  if (event.type === "llm.response") return details.tool ? `proposal: ${details.tool}` : "final model answer";
  if (event.type === "registry.updated") return `${details.tools?.length || 0} server-owned tools registered`;
  if (event.type === "observation.appended") return `${details.tool} result added to model state`;
  return Object.entries(details).filter(([key]) => !["trace_id", "span_id"].includes(key)).slice(0, 2).map(([key, value]) => `${key}: ${shortValue(value)}`).join(" | ") || event.title;
}

async function loadTools() {
  const response = await fetch("/api/tools");
  if (response.ok) renderTools(await response.json());
}

async function refreshTools() {
  elements.refresh.disabled = true;
  elements.refresh.textContent = "Discovering...";
  try {
    const response = await fetch("/api/discovery/refresh", { method: "POST" });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || "Discovery failed");
    renderTools(data);
  } catch (error) {
    elements.registrySource.textContent = error.message;
  } finally {
    elements.refresh.disabled = false;
    elements.refresh.textContent = "Refresh discovery";
  }
}

function renderTools(data) {
  const tools = data.tools || [];
  elements.registrySource.textContent = tools.length ? `Live source: ${data.source || "ops-mcp-server"}` : "No discovered tools";
  elements.registry.innerHTML = tools.map((tool) => `
    <tr>
      <td><strong>${escapeHtml(tool.name)}</strong><br><span class="section-note">${escapeHtml(tool.description)}</span></td>
      <td><span class="boundary-tag">ops-mcp-server</span><br><span class="owner-note">via tools/list</span></td>
      <td><span class="schema-code">${escapeHtml(JSON.stringify(tool.parameters))}</span></td>
      <td>Generic <span class="schema-code">ClientSession.call_tool(name, arguments)</span></td>
    </tr>
  `).join("");
}

async function loadSystem() {
  const response = await fetch("/api/system").catch(() => null);
  if (!response || !response.ok) return;
  const data = await response.json();
  Object.entries(data.checks || {}).forEach(([name, value]) => {
    const dot = document.querySelector(`[data-service="${name}"] .status-dot`);
    if (dot) {
      dot.classList.toggle("up", value === "up");
      dot.classList.toggle("down", value !== "up");
    }
  });
}

function finishRun(run) {
  closeSource();
  elements.button.disabled = false;
  elements.runState.textContent = run.status;
  elements.runState.dataset.state = run.status;
  if (run.answer) {
    elements.answer.textContent = run.answer;
    elements.answerView.hidden = false;
  }
  if (run.error) showPayload({ type: "run.failed", phase: "run", details: { error: run.error, trace_id: run.trace_id } });
}

function failRun(message) {
  elements.button.disabled = false;
  elements.runState.textContent = "Failed";
  elements.runState.dataset.state = "failed";
  elements.payloadType.textContent = "client.error";
  elements.payload.textContent = JSON.stringify({ error: message }, null, 2);
}

function resetRun() {
  state.events = [];
  state.selectedId = null;
  state.toolCalls = 0;
  state.autoFollow = true;
  elements.timeline.innerHTML = '<div class="empty-state"><strong>Starting run</strong><span>Opening the event stream.</span></div>';
  elements.payload.textContent = "{}";
  elements.payloadType.textContent = "-";
  elements.answerView.hidden = true;
  elements.facts.iteration.textContent = "0";
  elements.facts.tools.textContent = "0";
  elements.facts.phase.textContent = "-";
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
  return text.length > 70 ? `${text.slice(0, 67)}...` : text;
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[character]));
}

loadTools();
loadSystem();
setInterval(loadSystem, 15000);
