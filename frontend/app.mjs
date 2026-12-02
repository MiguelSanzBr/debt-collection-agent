import { formatMs, formatUsd, paths, phaseLabel, timeline, usageTotals } from "./lib.mjs";

const api = paths(window.location.origin);
const $ = (id) => document.getElementById(id);
const el = { banner: $("error-banner"), select: $("debtor-select"), hint: $("debtor-hint"), birth: $("test-birth"),
  cpf: $("test-cpf"), title: $("chat-title"), badge: $("phase-badge"), messages: $("messages"),
  form: $("composer"), text: $("text"), send: $("send"), totals: $("trace-totals"),
  list: $("trace-list"), link: $("trace-link") };
let debtors = [];
let conversationId = null;

async function request(url, options) {
  let response;
  try {
    response = await fetch(url, options);
  } catch (error) {
    showError(`Sem conexão com a API: ${error.message}`);
    throw error;
  }
  if (!response.ok) {
    const body = await response.text();
    showError(`Erro ${response.status} em ${new URL(url).pathname}: ${body}`);
    throw new Error(`HTTP ${response.status}`);
  }
  return response.status === 204 ? null : response.json();
}

const post = (url, body) => request(url, { method: "POST", headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body ?? {}) });

function showError(message) {
  el.banner.textContent = message;
  el.banner.hidden = false;
}

function addBubble(role, text, meta = "") {
  const bubble = document.createElement("div");
  bubble.className = `bubble bubble--${role}`;
  bubble.textContent = text;
  if (meta) bubble.append(Object.assign(document.createElement("small"), { textContent: meta }));
  el.messages.append(bubble);
  el.messages.scrollTop = el.messages.scrollHeight;
}

function setPhase(phase) {
  el.badge.textContent = phaseLabel(phase);
  el.badge.hidden = false;
}

function showDebtor() {
  const debtor = debtors.find((d) => d.id === el.select.value);
  el.hint.textContent = debtor?.hint ?? "";
  el.birth.textContent = debtor?.birth_date ?? "-";
  el.cpf.textContent = debtor?.cpf_prefix ?? "-";
}

async function showTrace(traceId) {
  const { events, usage } = await request(api.trace(traceId));
  const totals = usageTotals(usage);
  el.totals.textContent = `Tokens: ${totals.input} entrada, ${totals.output} saída, ` +
    `${totals.cacheRead} cache lido, ${totals.cacheWrite} cache gravado. Custo ${formatUsd(totals.costUsd)}`;
  el.list.replaceChildren(...timeline(events).map(({ kind, title, detail }) => {
    const item = document.createElement("li");
    item.className = kind;
    item.append(Object.assign(document.createElement("strong"), { textContent: title }),
      Object.assign(document.createElement("span"), { textContent: detail }));
    return item;
  }));
  el.link.href = `/log?trace=${encodeURIComponent(traceId)}`;
  el.link.hidden = false;
}

function setComposer(enabled) {
  el.text.disabled = !enabled;
  el.send.disabled = !enabled;
  if (enabled) el.text.focus();
}

async function newConversation() {
  el.banner.hidden = true;
  el.messages.replaceChildren();
  setComposer(false);
  const debtor = debtors.find((d) => d.id === el.select.value);
  el.title.textContent = debtor ? debtor.first_name : "Conversa";
  const data = await post(api.conversations, { debtor_id: el.select.value }).catch(() => null);
  if (!data) return;
  conversationId = data.conversation_id;
  addBubble("agent", data.reply);
  setPhase(data.phase);
  setComposer(true);
  await showTrace(data.trace_id).catch(() => {});
}

async function sendMessage(text) {
  addBubble("debtor", text);
  setComposer(false);
  try {
    const data = await post(api.messages(conversationId), { text });
    addBubble("agent", data.reply, `${formatUsd(data.cost_usd)} · ${formatMs(data.latency_ms)}`);
    setPhase(data.phase);
    await showTrace(data.trace_id);
  } catch {
    // o banner já mostrou o erro
  } finally {
    setComposer(true);
  }
}

async function loadDebtors() {
  debtors = await request(api.debtors);
  el.select.replaceChildren(...debtors.map((d) => new Option(`${d.first_name} (${d.id})`, d.id)));
  showDebtor();
}

el.select.addEventListener("change", showDebtor);
$("new-chat").addEventListener("click", newConversation);
$("reseed").addEventListener("click", async () => {
  await post(api.seed).catch(() => null);
  await loadDebtors().catch(() => {});
});
el.form.addEventListener("submit", (event) => {
  event.preventDefault();
  const text = el.text.value.trim();
  if (!text) return;
  el.text.value = "";
  sendMessage(text);
});

loadDebtors().catch(() => {});
