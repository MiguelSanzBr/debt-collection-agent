import { formatMs, formatUsd, paths, phaseLabel, timeline, traceSummary } from "./lib.mjs";

const api = paths(window.location.origin);
const $ = (id) => document.getElementById(id);
const REFRESH_MS = 5000;
const LEVELS = {
  decision: "ok", tool: "ok", phase: "running", turn: "ok", guardrail: "warn", event: "running",
};

const state = { traces: [], selected: null, trace: null, timer: null };

const make = (tag, className, text = "") =>
  Object.assign(document.createElement(tag), { className, textContent: text });

function setStatus(kind, text) {
  $("flow-trace-status").className = `trace-status-pill trace-status-pill--${kind}`;
  $("flow-trace-status").textContent = text;
}

async function getJson(url) {
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return await response.json();
  } catch (error) {
    setStatus("error", "Erro de rede");
    error.message = `Falha ao consultar ${new URL(url).pathname}: ${error.message}`;
    throw error;
  }
}

function renderList() {
  const items = state.traces.map((t) => {
    const button = make("button", "flow-trace-item flow-trace-item--ok");
    button.type = "button";
    button.classList.toggle("flow-trace-item--active", t.trace_id === state.selected);
    const top = make("span", "flow-trace-item__top");
    top.append(make("span", "flow-trace-item__path", `${t.conversation_id} · turno ${t.turn}`),
      make("span", "badge badge--phase1", phaseLabel(t.phase)));
    const meta = make("span", "flow-trace-item__meta");
    meta.append(make("span", "", formatUsd(t.cost_usd)), make("span", "", formatMs(t.latency_ms)),
      make("span", "", new Date(t.created_at).toLocaleTimeString("pt-BR")));
    button.append(top, meta);
    button.addEventListener("click", () => select(t.trace_id));
    return button;
  });
  const empty = make("div", "flow-empty", "Nenhum trace ainda.");
  $("flow-trace-list").replaceChildren(...(items.length ? items : [empty]));
}

function renderFlow() {
  const { events } = state.trace;
  const items = timeline(events).map((item, i) => {
    const step = make("li", "flow-step");
    const node = make("button", `flow-node flow-node--${LEVELS[item.kind]}`);
    if (item.kind === "decision") node.classList.add("flow-node--decision");
    node.type = "button";
    node.append(make("span", "flow-node__chip flow-node__chip--component", item.kind),
      make("span", "flow-node__title", item.title));
    if (item.detail) node.append(make("span", "flow-node__dur", item.detail));
    node.addEventListener("click", () => {
      document.querySelector(".flow-node--selected")?.classList.remove("flow-node--selected");
      node.classList.add("flow-node--selected");
      $("flow-detail-id").textContent = `#${i + 1}`;
      $("flow-detail-json").textContent = JSON.stringify(events[i], null, 2);
    });
    step.append(node);
    return step;
  });
  const pipeline = make("ol", "flow-pipeline");
  pipeline.append(...items);
  $("flow-canvas").replaceChildren(pipeline);
}

// Decisions are not trace events: join this turn's row from /decisions as a synthetic event.
async function addDecision(row) {
  if (!row || state.trace.events.some((e) => e.kind === "decision")) return;
  const rows = await getJson(api.decisions(row.conversation_id)).catch(() => []);
  const d = rows.find((r) => r.turn === row.turn);
  if (!d) return;
  const payload = { action: d.action, rule_ids: d.rule_ids, explanation: d.explanation,
    inputs: d.inputs };
  state.trace.events.unshift({ kind: "decision", payload, created_at: d.created_at });
}

async function select(traceId) {
  state.selected = traceId;
  renderList();
  state.trace = null;
  $("flow-copy-summary").disabled = true;
  $("flow-copy-log").disabled = true;
  try {
    state.trace = await getJson(api.trace(traceId));
  } catch (error) {
    $("flow-canvas").replaceChildren(make("div", "flow-empty", error.message));
    throw error;
  }
  const row = state.traces.find((t) => t.trace_id === traceId);
  await addDecision(row);
  $("flow-head-title").textContent = row ? `${row.conversation_id} · turno ${row.turn}` : traceId;
  $("flow-head-sub").textContent = traceId;
  $("flow-detail-id").textContent = "--";
  $("flow-detail-json").textContent = "Clique em um nó do fluxo para ver os dados completos.";
  setStatus("completed", "Carregado");
  $("flow-copy-summary").disabled = false;
  $("flow-copy-log").disabled = false;
  history.replaceState(null, "", `?trace=${encodeURIComponent(traceId)}`);
  renderFlow();
}

async function loadList({ quiet = false } = {}) {
  try {
    state.traces = await getJson(api.traces(50));
  } catch (error) {
    if (!quiet) $("flow-trace-list").replaceChildren(make("div", "flow-empty", error.message));
    throw error;
  }
  renderList();
}

async function copy(button, text, idle) {
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = "Copiado";
  } catch {
    button.textContent = "Falhou";
  }
  setTimeout(() => { button.textContent = idle; }, 1500);
}

$("flow-copy-summary").addEventListener("click", (e) =>
  copy(e.currentTarget, traceSummary(state.trace), "Copiar resumo"));
$("flow-copy-log").addEventListener("click", (e) =>
  copy(e.currentTarget, JSON.stringify(state.trace, null, 2), "Copiar log"));
$("flow-autorefresh").addEventListener("change", (e) => {
  clearInterval(state.timer);
  const poll = () => loadList({ quiet: true }).catch(() => {});
  state.timer = e.target.checked ? setInterval(poll, REFRESH_MS) : null;
});

loadList().catch(() => {});
const initial = new URLSearchParams(window.location.search).get("trace");
if (initial) select(initial).catch(() => {});
