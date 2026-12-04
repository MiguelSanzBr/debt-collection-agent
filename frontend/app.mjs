import {
  OPENING_WHY, audioMime, authorLabel, blockReasons, brDate, costRows, filled, panelWidth, decisionText, filterEvents, isDebtor,
  encodeWav, isSilent, rms, sentences, vadStep,
  paths, phaseLabel, shortcutTexts, timeline, totalsText, turnMeta, usageTotals,
  voiceMeta, voiceStatus,
} from "./lib.mjs";

const api = paths(window.location.origin);
const $ = (id) => document.getElementById(id);
const FILTERS = {
  all: "Todos", decision: "Decisão", tool: "Ferramentas", phase: "Fase", turn: "Turno",
  guardrail: "Guardrail",
};
const LEVELS = {
  decision: "info", tool: "info", phase: "debug", turn: "info", guardrail: "warn", event: "debug",
};

const state = {
  debtors: [], conversations: [], current: null, events: [], filter: "all",
  // voz: speechTurn invalida falas a caminho (resposta nova, microfone, troca de conversa)
  mode: "text", recorder: null, micStarting: false, playing: null, audioUrl: null, speechTurn: 0,
  transcribing: false, waiting: false, speaking: false, holding: false,
};

const make = (tag, className, text = "") =>
  Object.assign(document.createElement(tag), { className, textContent: text });

// ---------- HTTP ----------
function showError(message) {
  $("error-banner").textContent = message;
  $("error-banner").hidden = false;
}

function setConnection(ok) {
  $("connection-pill").classList.toggle("connection-pill--error", !ok);
  $("connection-text").textContent = ok ? "API conectada" : "API sem resposta";
}

function recordExchange(method, url, request, status, response) {
  $("api-method").textContent = method;
  $("api-method").className = `api-method-badge api-method-badge--${method.toLowerCase()}`;
  $("api-url").textContent = url;
  $("api-request-payload").textContent = JSON.stringify(request ?? {}, null, 2);
  $("api-status-code").textContent = String(status);
  const outcome = status < 400 ? "success" : "error";
  $("api-status-code").className = `api-status-badge api-status-badge--${outcome}`;
  $("api-response-payload").textContent = JSON.stringify(response, null, 2);
}

async function request(url, method = "GET", body) {
  let response;
  try {
    response = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (error) {
    setConnection(false);
    showError(`Sem conexão com a API (${new URL(url).pathname}): ${error.message}`);
    throw error;
  }
  setConnection(true);
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  recordExchange(method, url, body, response.status, data);
  if (!response.ok) {
    const reasons = data?.reasons;
    const path = new URL(url).pathname;
    showError(reasons
      ? `Conversa não aberta: ${blockReasons(reasons)}`
      : `Erro ${response.status} em ${path}`);
    throw Object.assign(new Error(`HTTP ${response.status}`), { reasons });
  }
  return data;
}

// ---------- Chat ----------
function addBubble(role, text, meta = "", why = "") {
  const wrapper = make("div", `message message--${isDebtor(role) ? "outgoing" : "incoming"}`);
  wrapper.append(make("div", "message__author", authorLabel(role)), make("div", "message__text", text));
  if (why) wrapper.append(make("div", "message__why", why));
  if (meta) wrapper.append(make("div", "message__meta", meta));
  $("messages").append(wrapper);
  $("messages").scrollTop = $("messages").scrollHeight;
  return wrapper;
}

function showTyping() {
  const bubble = addBubble("agent", "Respondendo…");
  bubble.classList.add("message--typing");
  return bubble;
}

function setComposer(enabled) {
  $("message-input").disabled = !enabled;
  $("send-button").disabled = !enabled;
  if (enabled) $("message-input").focus();
}

function setPhase(phase) {
  $("phase-badge").textContent = phaseLabel(phase);
  $("phase-badge").hidden = false;
  if (state.current) state.current.phase = phase;
  renderConversations();
}

function renderConversations() {
  $("conversation-list").replaceChildren(...state.conversations.map((c) => {
    const card = make("button", "conversation-card");
    card.type = "button";
    card.classList.toggle("conversation-card--active", c === state.current);
    const row = make("span", "conversation-card__row");
    row.append(make("strong", "", c.name));
    const content = make("span", "conversation-card__content");
    content.append(row, make("span", "conversation-card__preview", phaseLabel(c.phase)));
    card.append(content);
    card.addEventListener("click", () => openExisting(c));
    return card;
  }));
}

function clearTrace() {
  state.events = [];
  $("trace-status").textContent = "Aguardando";
  $("trace-status").className = "trace-status-pill trace-status-pill--idle";
  $("trace-totals").textContent = "";
  $("open-flow-link").hidden = true;
  $("trace-event-id").textContent = "--";
  $("decision-list").replaceChildren();
  $("trace-detail-json").textContent = "{}";
  renderTimeline();
}

function select(conversation) {
  clearTrace();
  state.current = conversation;
  $("chat-title").textContent = `Devedor: ${conversation.name}`;
  $("assistant-status").textContent = "Você é o devedor; o agente responde à esquerda";
  $("error-banner").hidden = true;
  $("messages").replaceChildren();
  stopPlayback();
  if (state.recorder) stopRecording(false);
  renderConversations();
}

// "Nova conversa" promete contexto limpo: se o devedor já tem conversa aberta (de outra aba ou
// de antes de recarregar a página, fora da lista), o sandbox a encerra e abre outra.
async function openFresh(debtorId) {
  const open = () => request(api.conversations, "POST", { debtor_id: debtorId });
  try {
    return await open();
  } catch (error) {
    if (error.reasons?.join() !== "conversation_already_open") throw error;
    await request(api.closeOpen(debtorId), "POST");
    state.conversations.filter((c) => c.debtorId === debtorId).forEach((c) => {
      c.phase = "CLOSED";
    });
    $("error-banner").hidden = true;
    return open();
  }
}

async function openNew() {
  const debtor = selectedDebtor();
  const data = await openFresh(debtor.id).catch(() => null);
  if (!data) return;
  const name = `${debtor.first_name} (${debtor.id})`; // the agent is also called Ana
  const conversation = { id: data.conversation_id, name, phase: data.phase, debtorId: debtor.id };
  state.conversations.unshift(conversation);
  select(conversation);
  const bubble = addBubble("agent", data.reply, "", OPENING_WHY);
  setPhase(data.phase);
  setComposer(true);
  speak(data.reply, bubble);
  await showTrace(data.trace_id).catch(() => {});
}

async function openExisting(conversation) {
  const data = await request(api.conversation(conversation.id)).catch(() => null);
  if (!data) return;
  select(conversation);
  data.messages.forEach((m) => addBubble(m.role, m.content));
  setPhase(data.phase);
  setComposer(true);
  loadDecisions().catch(() => {});
}

async function sendMessage(text, meta = "") {
  const id = state.current.id;
  addBubble("debtor", text, meta);
  setComposer(false);
  const typing = showTyping();
  state.waiting = true;
  renderVoice();
  try {
    const data = await request(api.messages(id), "POST", { text }).finally(() => {
      state.waiting = false;
      renderVoice();
    });
    typing.remove();
    if (state.current?.id !== id) return; // a resposta é de outra conversa
    const meta = turnMeta(data);
    const bubble = addBubble("agent", data.reply, meta,
      data.decision ? decisionText(data.decision) : "");
    setPhase(data.phase);
    speak(data.reply, bubble);
    await showTrace(data.trace_id);
    loadDecisions().catch(() => {});
    if ($("tab-costs").classList.contains("dev-tab-content--active")) loadCosts().catch(() => {});
  } catch {
    typing.remove(); // o banner já mostrou o erro
  } finally {
    setComposer(true);
  }
}

// ---------- Voz (Voicebox pela API: STT da fala, TTS da resposta) ----------
async function voiceRequest(url, body, contentType, shown) {
  let response;
  try {
    response = await fetch(url, { method: "POST", headers: { "Content-Type": contentType }, body });
  } catch (error) {
    setConnection(false);
    showError(`Sem conexão com a API (${new URL(url).pathname}): ${error.message}`);
    throw error;
  }
  setConnection(true);
  const json = response.headers.get("content-type")?.includes("json");
  const data = json ? await response.json().catch(() => null) : null;
  const audio = { audio: response.headers.get("content-type") };
  recordExchange("POST", url, shown, response.status, data ?? audio);
  if (!response.ok) {
    showError(data?.detail ?? `Erro ${response.status} em ${new URL(url).pathname}`);
    throw new Error(`HTTP ${response.status}`);
  }
  return data ?? response;
}

function releaseAudio() {
  state.playing?.pause();
  if (state.audioUrl) URL.revokeObjectURL(state.audioUrl);
  state.playing = state.audioUrl = null;
}

function stopPlayback() {
  state.speechTurn += 1;
  state.speaking = false;
  releaseAudio();
  renderVoice();
}

function fetchSpeech(text) {
  return voiceRequest(api.speak, JSON.stringify({ text }), "application/json", { text })
    .then(async (r) => ({ audio: await r.blob(), ms: Number(r.headers.get("x-latency-ms")) }))
    .catch(() => null);
}

function play(audio) {
  releaseAudio();
  state.audioUrl = URL.createObjectURL(audio);
  state.playing = new Audio(state.audioUrl);
  const done = new Promise((resolve) => {
    ["ended", "pause", "error"].forEach((e) => state.playing.addEventListener(e, resolve));
  });
  return state.playing.play().then(() => done.then(() => true), (error) => {
    showError(`Áudio não tocou: ${error.message}`);
    return false;
  });
}

// Fala frase a frase: a próxima é gerada enquanto a atual toca, então o primeiro som sai no
// tempo de uma frase, não da resposta inteira.
async function speak(text, bubble) {
  if (!isVoice()) return;
  stopPlayback(); // resposta nova substitui a anterior
  const turn = state.speechTurn;
  // voltou ao texto, trocou de conversa, começou a falar ou chegou resposta mais nova: para
  const current = () => turn === state.speechTurn && isVoice() && !state.recorder;
  state.speaking = true;
  renderVoice();
  try {
    const parts = sentences(text);
    let next = parts.length ? fetchSpeech(parts[0]) : null;
    for (let i = 0; next; i += 1) {
      const spoken = await next;
      if (!spoken || !current()) return;
      next = i + 1 < parts.length ? fetchSpeech(parts[i + 1]) : null;
      if (i === 0) {
        const meta = bubble.querySelector(".message__meta")
          ?? bubble.appendChild(make("div", "message__meta"));
        // latência até o primeiro som, a que o devedor sente
        meta.textContent = [meta.textContent, voiceMeta("TTS", spoken.ms)].filter(Boolean)
          .join(" · ");
      }
      if (!(await play(spoken.audio)) || !current()) return;
      // respiro entre frases: o Kokoro corta o silêncio das bordas e as frases emendavam
      if (next) await new Promise((resolve) => setTimeout(resolve, SENTENCE_PAUSE_MS));
    }
  } finally {
    if (turn === state.speechTurn) { // quem interrompeu já atualizou o status
      state.speaking = false;
      renderVoice();
    }
  }
}

const isVoice = () => state.mode === "voice";
const SENTENCE_PAUSE_MS = 350;

// Texto e voz são módulos à parte: cada um mostra só o seu jeito de falar com o agente.
function setMode(mode) {
  state.mode = mode;
  document.querySelectorAll(".mode-switch__btn").forEach((b) =>
    b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
  $("chat-form").hidden = isVoice();
  $("voice-panel").hidden = !isVoice();
  document.querySelector(".test-shortcuts").hidden = isVoice(); // atalhos preenchem o campo
  if (isVoice()) return;
  stopPlayback();
  if (state.recorder) stopRecording(false);
}

function renderVoice() {
  const status = {
    open: Boolean(state.current), recording: Boolean(state.recorder), holding: state.holding,
    transcribing: state.transcribing, waiting: state.waiting, speaking: state.speaking,
  };
  $("voice-status").textContent = voiceStatus(status);
  $("mic-button").disabled = !status.open || status.transcribing || status.waiting;
}

function setRecording(on) {
  $("mic-button").classList.toggle("mic-button--recording", on);
  $("mic-button").setAttribute("aria-pressed", String(on));
  $("mic-button").setAttribute("aria-label", on ? "Parar e enviar" : "Falar");
  renderVoice();
}

async function startRecording() {
  stopPlayback(); // o devedor falando interrompe a assistente
  const id = state.current?.id;
  const mimeType = audioMime((m) => MediaRecorder.isTypeSupported(m));
  let stream;
  state.micStarting = true; // 2º clique durante o pedido de permissão não abre outro microfone
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    showError(`Microfone indisponível: ${error.message}`);
    return;
  } finally {
    state.micStarting = false;
  }
  if (!isVoice() || state.current?.id !== id) { // mudou algo durante o pedido de permissão
    stream.getTracks().forEach((t) => t.stop());
    return;
  }
  const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : {});
  const chunks = [];
  recorder.addEventListener("dataavailable", (e) => chunks.push(e.data));
  const stopListening = listenForEndOfSpeech(stream, recorder);
  recorder.addEventListener("stop", () => {
    stopListening();
    stream.getTracks().forEach((t) => t.stop());
    state.recorder = null;
    setRecording(false);
    const audio = new Blob(chunks, { type: recorder.mimeType });
    if (recorder.send && state.current?.id === id) transcribeAndSend(audio, id);
  });
  state.recorder = recorder;
  recorder.start();
  setRecording(true);
  $("error-banner").hidden = true;
}

// Encerra o turno sozinho quando o devedor para de falar, a menos que esteja segurando o botão.
function listenForEndOfSpeech(stream, recorder) {
  const context = new AudioContext();
  const analyser = context.createAnalyser();
  context.createMediaStreamSource(stream).connect(analyser);
  const frame = new Float32Array(analyser.fftSize);
  let vad = null;
  const timer = setInterval(() => {
    analyser.getFloatTimeDomainData(frame);
    vad = vadStep(vad, rms(frame), performance.now());
    if (vad.done && !state.holding && state.recorder === recorder) stopRecording(true);
  }, 50);
  return () => {
    clearInterval(timer);
    context.close();
  };
}

function stopRecording(send) {
  state.recorder.send = send;
  state.recorder.stop();
}

const STT_RATE = 16000; // o que o Whisper usa

// Decodifica o que o navegador gravou (WebM, Ogg ou MP4) e reamostra para 16 kHz mono.
async function decodeForStt(audio) {
  const context = new AudioContext();
  try {
    const decoded = await context.decodeAudioData(await audio.arrayBuffer());
    const frames = Math.max(1, Math.ceil(decoded.duration * STT_RATE));
    const offline = new OfflineAudioContext(1, frames, STT_RATE);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start();
    return (await offline.startRendering()).getChannelData(0);
  } finally {
    context.close();
  }
}

async function transcribeAndSend(audio, id) {
  state.transcribing = true; // já na conversão, para o status não voltar a "Toque" no meio
  renderVoice();
  let data;
  try {
    const samples = await decodeForStt(audio).catch(() => null);
    // em silêncio o Whisper inventa frase ("E aí"), que iria ao agente como fala do devedor
    if (!samples || isSilent(samples, STT_RATE)) {
      showError("Não ouvi nada. Fale perto do microfone e tente de novo.");
      return;
    }
    const body = new Blob([encodeWav(samples, STT_RATE)], { type: "audio/wav" });
    setComposer(false);
    const bubble = addBubble("debtor", "Transcrevendo…");
    bubble.classList.add("message--typing");
    data = await voiceRequest(api.transcribe, body, body.type,
      { audio: `${body.type}, ${body.size} bytes (gravado: ${audio.type})` }).catch(() => null);
    bubble.remove();
  } finally {
    state.transcribing = false;
    renderVoice();
  }
  if (state.current?.id !== id) return; // trocou de conversa enquanto transcrevia: descarta
  if (data) await sendMessage(data.text, voiceMeta("STT", data.latency_ms));
  else setComposer(true);
}

// ---------- Trace ----------
function renderTimeline() {
  const events = filterEvents(state.events, state.filter);
  const items = timeline(events);
  $("log-viewer").replaceChildren(...items.map((item, i) => {
    const button = make("button", `log-item trace-event log-item--${LEVELS[item.kind]}`);
    button.type = "button";
    button.append(make("span", "trace-event__component", item.kind),
      make("span", "trace-event__stage", item.title),
      make("span", "trace-event__message", item.detail));
    button.addEventListener("click", () => showEvent(events[i], i));
    return button;
  }));
}

function showEvent(event, index) {
  $("trace-event-id").textContent = `#${index + 1}`;
  $("trace-detail-json").textContent = JSON.stringify(event, null, 2);
}

async function showTrace(traceId) {
  const { events, usage } = await request(api.trace(traceId));
  state.events = events;
  $("trace-status").textContent = "Concluído";
  $("trace-status").className = "trace-status-pill trace-status-pill--completed";
  $("trace-totals").textContent = totalsText(usageTotals(usage));
  $("open-flow-link").href = `/log?trace=${encodeURIComponent(traceId)}`;
  $("open-flow-link").hidden = false;
  renderTimeline();
}

function renderFilters() {
  $("trace-filters").replaceChildren(...Object.entries(FILTERS).map(([key, label]) => {
    const button = make("button", "trace-filter", label);
    button.type = "button";
    button.classList.toggle("trace-filter--active", key === state.filter);
    button.addEventListener("click", () => {
      state.filter = key;
      renderFilters();
      renderTimeline();
    });
    return button;
  }));
}

// ---------- Decisões ----------
const pretty = (value) => JSON.stringify(value ?? null, null, 2);

function decisionCard(d) {
  const card = make("div", "decision-card");
  card.append(make("div", "decision-card__title", `Turno ${d.turn} · ${decisionText(d)}`),
    make("div", "decision-card__meta",
      `Intérprete: ${d.interpreter_model ?? "-"} · Roteador: ${d.router_note || "-"}`));
  const parts = { Sinais: filled(d.signals), Entradas: d.inputs, Fatos: d.facts };
  for (const [label, value] of Object.entries(parts)) {
    card.append(make("pre", "", `${label}: ${pretty(value)}`));
  }
  return card;
}

async function loadDecisions() {
  if (!state.current) return;
  const id = state.current.id;
  const rows = await request(api.decisions(id));
  if (state.current?.id !== id) return; // resposta de outra conversa
  $("decision-list").replaceChildren(...rows.map(decisionCard).reverse());
}

// ---------- Custos ----------
async function loadCosts() {
  const rows = costRows(await request(api.costs($("costs-group").value)));
  $("costs-body").replaceChildren(...rows.map((r) => {
    const tr = document.createElement("tr");
    const cells = [r.key, r.calls, r.input, r.output, r.cost];
    tr.append(...cells.map((v) => make("td", "", String(v))));
    return tr;
  }));
}

// ---------- Sidebar ----------
const selectedDebtor = () => state.debtors.find((d) => d.id === $("debtor-select").value);

function showDebtor() {
  const debtor = selectedDebtor();
  $("debtor-hint").textContent = debtor?.hint ?? "";
  $("test-birth").textContent = debtor ? brDate(debtor.birth_date) : "-";
  $("test-cpf").textContent = debtor?.cpf_prefix ?? "-";
  $("shortcuts").replaceChildren(...shortcutTexts(debtor ?? null).map(({ label, text }) => {
    const pill = make("button", "shortcut-pill", label);
    pill.type = "button";
    pill.addEventListener("click", () => {
      $("message-input").value = text;
      $("message-input").focus();
    });
    return pill;
  }));
}

async function loadDebtors() {
  state.debtors = await request(api.debtors);
  const options = state.debtors.map((d) => new Option(`${d.first_name} (${d.id})`, d.id));
  $("debtor-select").replaceChildren(...options);
  showDebtor();
}

function showTab(name) {
  document.querySelectorAll(".dev-tab-btn").forEach((b) => {
    b.classList.toggle("dev-tab-btn--active", b.dataset.tab === name);
    b.setAttribute("aria-pressed", String(b.dataset.tab === name));
  });
  document.querySelectorAll(".dev-tab-content").forEach((c) =>
    c.classList.toggle("dev-tab-content--active", c.id === `tab-${name}`));
  if (name === "costs") loadCosts().catch(() => {});
  if (name === "decisions") loadDecisions().catch(() => {});
}

document.querySelectorAll(".dev-tab-btn").forEach((b) =>
  b.addEventListener("click", () => showTab(b.dataset.tab)));
$("debtor-select").addEventListener("change", showDebtor);
document.querySelectorAll(".mode-switch__btn").forEach((b) =>
  b.addEventListener("click", () => setMode(b.dataset.mode)));
function toggleMic() {
  if (state.recorder) stopRecording(true);
  else if (!state.micStarting) startRecording();
}

// Segurar e soltar envia; toque curto começa a gravar e o próximo toque envia.
const HOLD_MS = 400;
let pressedAt = 0; // 0: este toque não começou a gravação, então soltar não envia
$("mic-button").addEventListener("pointerdown", (e) => {
  if (e.button !== 0 || $("mic-button").disabled) return;
  pressedAt = state.recorder || state.micStarting ? 0 : Date.now();
  state.holding = pressedAt > 0;
  toggleMic();
});
const releaseMic = () => {
  if (pressedAt && Date.now() - pressedAt >= HOLD_MS && state.recorder) stopRecording(true);
  pressedAt = 0;
  state.holding = false;
  renderVoice();
};
$("mic-button").addEventListener("pointerup", releaseMic);
$("mic-button").addEventListener("pointercancel", releaseMic);
$("mic-button").addEventListener("click", (e) => { if (e.detail === 0) toggleMic(); }); // teclado
$("new-chat-button").addEventListener("click", () => openNew());
$("reseed-button").addEventListener("click", async () => {
  const seeded = await request(api.seed, "POST").then(() => true, () => false);
  if (!seeded) return;
  state.conversations = [];
  state.current = null;
  stopPlayback();
  if (state.recorder) stopRecording(false);
  renderConversations();
  setComposer(false);
  $("messages").replaceChildren();
  $("chat-title").textContent = "Nenhuma conversa";
  $("phase-badge").hidden = true;
  $("assistant-status").textContent = "Abra uma conversa para começar";
  clearTrace();
  await loadDebtors().catch(() => {});
});
$("decisions-reload").addEventListener("click", () => loadDecisions().catch(() => {}));
$("costs-group").addEventListener("change", () => loadCosts().catch(() => {}));
$("costs-reload").addEventListener("click", () => loadCosts().catch(() => {}));
$("chat-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("message-input").value.trim();
  if (!text) return;
  $("message-input").value = "";
  sendMessage(text);
});

// ---------- Painéis redimensionáveis ----------
const shell = document.querySelector(".app-shell");
const PANELS = {
  sidebar: { cssVar: "--sidebar-w", el: document.querySelector(".sidebar"), other: "dev" },
  dev: { cssVar: "--dev-w", el: $("dev-panel"), other: "sidebar" },
};
const store = {  // per-viewer convenience: the page works the same without it
  get: (key) => { try { return localStorage.getItem(key); } catch { return null; } },
  set: (key, value) => { try { localStorage.setItem(key, value); } catch { /* sem storage */ } },
  drop: (key) => { try { localStorage.removeItem(key); } catch { /* sem storage */ } },
};

function resizeTo(panel, pointerX) {
  const { cssVar, other } = PANELS[panel];
  const otherWidth = PANELS[other].el.getBoundingClientRect().width;
  const px = panelWidth(panel, pointerX, shell.getBoundingClientRect(), otherWidth);
  shell.style.setProperty(cssVar, `${px}px`);
  store.set(`panel:${panel}`, String(px));
}

// pointer position that would give `panel` this width
const edgeAt = (panel, width) => {
  const r = shell.getBoundingClientRect();
  return panel === "sidebar" ? r.left + width : r.right - width;
};

document.querySelectorAll(".resizer").forEach((handle) => {
  const panel = handle.dataset.panel;
  const done = () => document.body.classList.remove("resizing");
  handle.addEventListener("pointerdown", (e) => {
    handle.setPointerCapture(e.pointerId);
    document.body.classList.add("resizing");
  });
  handle.addEventListener("pointermove", (e) => {
    if (handle.hasPointerCapture(e.pointerId)) resizeTo(panel, e.clientX);
  });
  handle.addEventListener("pointerup", done);
  handle.addEventListener("lostpointercapture", done);
  handle.addEventListener("dblclick", () => {  // back to the default width
    shell.style.removeProperty(PANELS[panel].cssVar);
    store.drop(`panel:${panel}`);
  });
  handle.addEventListener("keydown", (e) => {
    const step = { ArrowRight: 24, ArrowLeft: -24 }[e.key];
    if (!step) return;
    e.preventDefault();
    const width = PANELS[panel].el.getBoundingClientRect().width;
    resizeTo(panel, edgeAt(panel, width + (panel === "sidebar" ? step : -step)));
  });
});

for (const panel of Object.keys(PANELS)) {
  const saved = Number(store.get(`panel:${panel}`));
  if (saved) resizeTo(panel, edgeAt(panel, saved));  // clamped to this window
}

$("session-api-url").textContent = window.location.origin;
renderFilters();
loadDebtors().catch(() => {});
