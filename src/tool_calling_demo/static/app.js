const eventTypes = [
  "run.queued", "run.started", "react.iteration.started", "llm.request", "llm.response",
  "tool.proposed", "tool.validated", "tool.execution.started", "tool.execution.completed",
  "api.request", "api.response", "react.observation", "react.decision", "run.completed", "run.failed"
];

const state = {
  run: null,
  events: [],
  source: null,
  filter: "all"
};

const el = {
  form: document.querySelector("#run-form"),
  button: document.querySelector("#run-button"),
  question: document.querySelector("#question"),
  timeline: document.querySelector("#timeline"),
  runState: document.querySelector("#run-state"),
  payload: document.querySelector("#payload"),
  payloadType: document.querySelector("#payload-type"),
  answerView: document.querySelector("#answer-view"),
  answer: document.querySelector("#answer"),
  traceLink: document.querySelector("#trace-link"),
  facts: {
    run: document.querySelector("#fact-run"),
    trace: document.querySelector("#fact-trace"),
    mode: document.querySelector("#fact-mode"),
    iteration: document.querySelector("#fact-iteration"),
    tools: document.querySelector("#fact-tools"),
    phase: document.querySelector("#fact-phase")
  }
};

el.form.addEventListener("submit", async (event) => {
  event.preventDefault();
  await startRun();
});

document.querySelectorAll(".phase-tab").forEach((button) => {
  button.addEventListener("click", () => {
    document.querySelectorAll(".phase-tab").forEach((item) => item.classList.remove("active"));
    button.classList.add("active");
    state.filter = button.dataset.phase;
    applyFilter();
  });
});

async function startRun() {
  if (state.source) state.source.close();
  state.events = [];
  el.timeline.replaceChildren(emptyState("Queueing run", "Waiting for the harness"));
  el.answerView.hidden = true;
  el.button.disabled = true;
  setRunState("queued");
  const mode = document.querySelector('input[name="mode"]:checked').value;
  try {
    const response = await fetch("/api/runs", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({question: el.question.value, mode})
    });
    if (!response.ok) throw new Error(`Run request failed: HTTP ${response.status}`);
    state.run = await response.json();
    updateRunFacts(state.run);
    connectEvents(state.run.events_url);
  } catch (error) {
    setRunState("failed");
    el.timeline.replaceChildren(emptyState("Run request failed", error.message));
    el.button.disabled = false;
  }
}

function connectEvents(url) {
  state.source = new EventSource(url);
  eventTypes.forEach((type) => {
    state.source.addEventListener(type, (message) => {
      const event = JSON.parse(message.data);
      addEvent(event);
      if (type === "run.started") setRunState("running");
      if (type === "run.completed" || type === "run.failed") finishRun();
    });
  });
  state.source.onerror = () => {
    if (!state.run || !["completed", "failed"].includes(state.run.status)) return;
    state.source.close();
  };
}

function addEvent(event) {
  if (state.events.length === 0) el.timeline.replaceChildren();
  state.events.push(event);
  const row = document.createElement("article");
  row.className = "event-row";
  row.dataset.phase = event.phase;
  row.dataset.eventId = String(event.id);

  const time = document.createElement("time");
  time.className = "event-time";
  time.textContent = new Date(event.timestamp * 1000).toLocaleTimeString([], {hour12: false, minute: "2-digit", second: "2-digit"});

  const track = document.createElement("div");
  track.className = "event-track";
  const dot = document.createElement("i");
  dot.className = "event-dot";
  track.append(dot);

  const content = document.createElement("div");
  content.className = "event-content";
  const heading = document.createElement("div");
  heading.className = "event-title";
  const title = document.createElement("span");
  title.textContent = event.title;
  const type = document.createElement("span");
  type.className = "event-type";
  type.textContent = event.type;
  heading.append(title, type);
  const summary = document.createElement("div");
  summary.className = "event-summary";
  summary.textContent = summarize(event.details);
  content.append(heading, summary);
  row.append(time, track, content);
  row.addEventListener("click", () => selectEvent(row, event));
  el.timeline.append(row);
  updateFromEvent(event);
  applyFilter();
  el.timeline.scrollTop = el.timeline.scrollHeight;
}

function selectEvent(row, event) {
  document.querySelectorAll(".event-row").forEach((item) => item.classList.remove("selected"));
  row.classList.add("selected");
  el.payloadType.textContent = event.type;
  el.payload.textContent = JSON.stringify(event.details, null, 2);
}

function updateFromEvent(event) {
  el.facts.phase.textContent = event.phase;
  if (event.type === "react.iteration.started") {
    const match = event.title.match(/(\d+)$/);
    if (match) el.facts.iteration.textContent = match[1];
  }
  if (event.type === "tool.execution.completed") {
    el.facts.tools.textContent = String(Number(el.facts.tools.textContent || 0) + 1);
  }
}

async function finishRun() {
  if (state.source) state.source.close();
  const response = await fetch(`/api/runs/${state.run.run_id}`);
  state.run = await response.json();
  setRunState(state.run.status);
  updateRunFacts(state.run);
  el.button.disabled = false;
  if (state.run.answer) {
    el.answer.textContent = state.run.answer;
    el.answerView.hidden = false;
  }
}

function updateRunFacts(run) {
  el.facts.run.textContent = run.run_id;
  el.facts.trace.textContent = run.trace_id;
  el.facts.mode.textContent = run.mode;
  el.facts.iteration.textContent = String(run.iterations || 0);
  el.facts.tools.textContent = String(run.tool_calls || 0);
  el.traceLink.href = run.trace_url;
  el.traceLink.classList.remove("disabled");
}

function setRunState(value) {
  el.runState.textContent = value;
  el.runState.dataset.state = value;
}

function summarize(details) {
  if (!details) return "";
  if (details.request?.method) return `${details.request.method} ${details.request.url}`;
  if (details.response?.status_code) return `HTTP ${details.response.status_code}`;
  if (details.tool) return `${details.tool}${details.boundary ? ` · ${details.boundary}` : ""}`;
  if (details.decision) return `decision: ${details.decision}`;
  if (details.model) return `${details.model} · ${details.duration_ms || 0} ms`;
  if (details.answer) return details.answer;
  if (details.error) return details.error;
  return Object.keys(details).filter((key) => !["trace_id", "span_id"].includes(key)).slice(0, 3).join(" · ");
}

function applyFilter() {
  document.querySelectorAll(".event-row").forEach((row) => {
    row.hidden = state.filter !== "all" && row.dataset.phase !== state.filter;
  });
}

function emptyState(title, detail) {
  const box = document.createElement("div");
  box.className = "empty-state";
  const strong = document.createElement("strong");
  strong.textContent = title;
  const span = document.createElement("span");
  span.textContent = detail;
  box.append(strong, span);
  return box;
}

async function loadTools() {
  const response = await fetch("/api/tools");
  const data = await response.json();
  const body = document.querySelector("#tool-registry");
  data.tools.forEach((tool) => {
    const row = document.createElement("tr");
    const name = document.createElement("td");
    name.textContent = tool.name;
    const boundary = document.createElement("td");
    const tag = document.createElement("span");
    tag.className = "boundary-tag";
    tag.textContent = tool.boundary;
    boundary.append(tag);
    const schema = document.createElement("td");
    schema.className = "schema-code";
    schema.textContent = Object.entries(tool.parameters.properties).map(([key, value]) => `${key}: ${value.type}`).join(", ");
    const executor = document.createElement("td");
    executor.textContent = tool.boundary === "REST API" ? "HTTP adapter" : "Python callable";
    row.append(name, boundary, schema, executor);
    body.append(row);
  });
}

async function refreshSystem() {
  const labels = ["agent", "shipping", "collector", "jaeger", "ollama"];
  try {
    const response = await fetch("/api/system");
    const data = await response.json();
    labels.forEach((name, index) => {
      const item = document.querySelectorAll("#system-status .status-item")[index];
      const dot = item.querySelector(".status-dot");
      const status = name === "agent" ? "up" : data.checks[name];
      dot.className = `status-dot ${status === "up" ? "up" : "down"}`;
    });
  } catch (_) {
    document.querySelectorAll("#system-status .status-dot").forEach((dot) => dot.className = "status-dot down");
  }
}

loadTools();
refreshSystem();
setInterval(refreshSystem, 15000);
