import { formatMs, formatUsd, paths, phaseLabel, timeline, usageTotals } from "./lib.mjs";

const api = paths(window.location.origin);
const $ = (id) => document.getElementById(id);
const rows = $("rows");
const detail = $("detail");

async function request(url) {
  try {
    const response = await fetch(url);
    if (!response.ok) throw new Error(`HTTP ${response.status}: ${await response.text()}`);
    $("error-banner").hidden = true;
    return await response.json();
  } catch (error) {
    $("error-banner").textContent = `Falha ao consultar ${new URL(url).pathname}: ${error.message}`;
    $("error-banner").hidden = false;
    throw error;
  }
}

const text = (tag, content) => Object.assign(document.createElement(tag), { textContent: content });

async function showDetail(traceId) {
  const { events, usage } = await request(api.trace(traceId));
  const totals = usageTotals(usage);
  const list = document.createElement("ol");
  list.append(...timeline(events).map(({ title, detail: info }) => {
    const item = document.createElement("li");
    item.append(text("strong", title), text("span", info));
    return item;
  }));
  detail.replaceChildren(text("h2", `Trace ${traceId}`),
    text("p", `Tokens: ${totals.input} entrada, ${totals.output} saída, ${totals.cacheRead} cache lido, ` +
      `${totals.cacheWrite} cache gravado. Custo ${formatUsd(totals.costUsd)}`), list);
  history.replaceState(null, "", `?trace=${encodeURIComponent(traceId)}`);
}

async function load() {
  const traces = await request(api.traces(50));
  rows.replaceChildren(...traces.map((t) => {
    const row = document.createElement("tr");
    row.append(text("td", new Date(t.created_at).toLocaleString("pt-BR")), text("td", t.conversation_id),
      text("td", t.turn), text("td", phaseLabel(t.phase)), text("td", formatUsd(t.cost_usd)),
      text("td", formatMs(t.latency_ms)));
    row.addEventListener("click", () => {
      rows.querySelector(".active")?.classList.remove("active");
      row.classList.add("active");
      showDetail(t.trace_id).catch(() => {});
    });
    return row;
  }));
}

$("refresh").addEventListener("click", () => load().catch(() => {}));
load().catch(() => {});
const initial = new URLSearchParams(window.location.search).get("trace");
if (initial) showDetail(initial).catch(() => {});
