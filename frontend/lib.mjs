const PHASES = {
  OPENING: "Abertura",
  IDENTIFICATION: "Identificação",
  NEGOTIATION: "Negociando",
  AWAITING_CONFIRMATION: "Aguardando confirmação",
  AGREEMENT_CLOSED: "Acordo fechado",
  CALLBACK_SCHEDULED: "Retorno agendado",
  HUMAN_HANDOFF: "Transferido para humano",
  CLOSED: "Encerrada",
};

export function paths(base) {
  const enc = encodeURIComponent;
  return {
    debtors: `${base}/debtors`,
    conversations: `${base}/conversations`,
    messages: (id) => `${base}/conversations/${enc(id)}/messages`,
    seed: `${base}/debug/seed`,
    closeOpen: (debtorId) => `${base}/debug/debtors/${enc(debtorId)}/close`,
    traces: (limit) => `${base}/debug/traces?limit=${limit}`,
    trace: (id) => `${base}/debug/traces/${enc(id)}`,
    decisions: (id) => `${base}/conversations/${enc(id)}/decisions`,
    conversation: (id) => `${base}/conversations/${enc(id)}`,
    costs: (groupBy) => `${base}/observability/costs?group_by=${enc(groupBy)}`,
    transcribe: `${base}/voice/transcribe`,
    speak: `${base}/voice/speak`,
  };
}

// Opus first: smallest upload; Safari only records MP4.
const RECORDING_TYPES = ["audio/webm;codecs=opus", "audio/ogg;codecs=opus", "audio/mp4"];

export const audioMime = (isSupported) => RECORDING_TYPES.find(isSupported) ?? "";

// WAV PCM 16 bits mono: o Voicebox lê com libsndfile, que não abre o WebM do Chrome.
export function encodeWav(samples, sampleRate) {
  const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const text = (at, s) => [...s].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVEfmt ");
  view.setUint32(16, 16, true); // tamanho do bloco fmt
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // bytes por segundo
  view.setUint16(32, 2, true); // bytes por amostra
  view.setUint16(34, 16, true);
  text(36, "data");
  view.setUint32(40, samples.length * 2, true);
  samples.forEach((x, i) => {
    const s = Math.max(-1, Math.min(1, x));
    view.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  });
  return view.buffer;
}

export const rms = (samples) =>
  Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / (samples.length || 1));

// Nenhuma janela de 50 ms passa de RMS 0,02 (≈ -34 dBFS): ninguém falou.
// shortcut: limiar fixo, não calibrado com microfone real; se cortar fala baixa, medir o RMS de
// gravações reais (com o ganho automático do navegador) e ajustar.
export function isSilent(samples, sampleRate, threshold = 0.02) {
  const size = Math.max(1, Math.round(sampleRate / 20));
  for (let start = 0; start < samples.length; start += size) {
    if (rms(samples.subarray(start, start + size)) >= threshold) return false;
  }
  return true;
}

// Fim de fala sem botão. Os primeiros 300 ms medem o ruído da sala (o menor RMS); fala é o que
// passa de 3× esse ruído (no mínimo o 0,02 de isSilent); 800 ms abaixo disso depois de alguma
// fala encerram o turno. Sem fala detectada nunca encerra: o botão continua valendo.
// shortcut: 800 ms e 3× escolhidos sem medir com devedores reais; ajustar com gravações de campo.
const VAD = { calibrateMs: 300, silenceMs: 800, minThreshold: 0.02, floorFactor: 3 };

export function vadStep(state, level, now) {
  const s = state ?? { start: now, floor: Infinity, heard: false, quietSince: null, done: false };
  if (now - s.start < VAD.calibrateMs) return { ...s, floor: Math.min(s.floor, level) };
  if (level >= Math.max(VAD.minThreshold, s.floor * VAD.floorFactor)) {
    return { ...s, heard: true, quietSince: null };
  }
  if (!s.heard) return s;
  const quietSince = s.quietSince ?? now;
  return { ...s, quietSince, done: now - quietSince >= VAD.silenceMs };
}

const REASONS = {
  no_eligible_debt: "Sem dívida elegível",
  outside_contact_window: "Fora da janela de contato",
  opt_out: "Devedor pediu para não ser contatado",
  verification_locked: "Verificação bloqueada",
  below_min_delay: "Antes do intervalo mínimo entre contatos",
  prescribed: "Dívida prescrita",
  conversation_already_open:
    "Já existe uma conversa em andamento com este devedor. Abra-a em “Conversas desta sessão” " +
    "ou clique em “Recriar dados” para começar do zero",
};

export const blockReasons = (reasons) =>
  reasons.length ? reasons.map((r) => REASONS[r] ?? r).join("; ") : "motivo não informado";

export const isDebtor = (role) => role === "debtor";

export const authorLabel = (role) => (isDebtor(role) ? "Você (devedor)" : "Agente");

export const filled = (obj) =>
  Object.fromEntries(Object.entries(obj ?? {}).filter(([, v]) => v !== null && v !== ""));

export const phaseLabel = (phase) => PHASES[phase] ?? phase;

export const formatUsd = (value) => `US$ ${value.toFixed(4).replace(".", ",")}`;

export const formatMs = (ms) =>
  ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1).replace(".", ",")} s`;

export const voiceMeta = (stage, ms) => `voz · ${stage} ${formatMs(ms)}`;

// O que o módulo de voz está fazendo; gravar vence falar porque o devedor interrompe a assistente.
export function voiceStatus({ open, recording, holding, transcribing, waiting, speaking }) {
  if (!open) return "Abra uma conversa para começar";
  if (recording && holding) return "Ouvindo… solte para enviar";
  if (recording) return "Ouvindo… envio quando você parar de falar";
  if (transcribing) return "Transcrevendo…";
  if (waiting) return "Agente pensando…";
  if (speaking) return "Agente falando… toque para responder";
  return "Segure o microfone para falar (ou toque para gravar)";
}

// Ponto, exclamação ou interrogação seguidos de espaço, ou quebra de linha: "R$ 1.153,33" e
// "12.345.678/0001-90" não quebram porque o ponto não vem antes de espaço.
export const sentences = (text) => text.split(/(?<=[.!?…])\s+|\n+/).map((s) => s.trim())
  .filter(Boolean);

const count = (n) => n.toLocaleString("pt-BR");

// Local models cost US$ 0: tokens are what measures them, so they always show; cost only if paid.
export function turnMeta({ cost_usd: cost = 0, input_tokens: input = 0, output_tokens: output = 0,
  latency_ms: ms }) {
  const tokens = input + output
    ? `${count(input + output)} tokens (${count(input)} entrada, ${count(output)} saída)`
    : "0 tokens";
  return [tokens, ...(cost > 0 ? [formatUsd(cost)] : []), formatMs(ms)].join(" · ");
}

const ACTIONS = {
  ask_identity: "Pedir identificação", identity_failed: "Identidade não confirmada",
  identity_locked: "Identidade bloqueada", close_third_party: "Encerrar com terceiro",
  present_offer: "Apresentar oferta", present_options: "Apresentar opções",
  floor_reached: "Piso atingido", propose: "Propor acordo", confirm: "Confirmar acordo",
  clarify: "Esclarecer", info: "Informar", handoff: "Passar para humano",
  callback: "Agendar retorno", opt_out: "Encerrar a pedido",
  closed: "Conversa já encerrada", counteroffer: "Contraproposta registrada",
  converse: "Conversa", resume: "Retomar negociação",
};

export const OPENING_WHY =
  "Por quê: mensagem de abertura padrão (template versionado, sem LLM)";

export const actionLabel = (action) => ACTIONS[action] ?? action ?? "-";

const rulesText = (d) => (d.rule_ids?.length ? d.rule_ids.join(", ") : "nenhuma");
const whyText = (d) => d.explanation || "sem explicação";

export const decisionText = (d) =>
  `Ação: ${actionLabel(d.action)} · Regras: ${rulesText(d)} · Porque: ${whyText(d)}`;

function toolDetail({ args, result } = {}) {
  const outcome = result?.ok
    ? `ok ${JSON.stringify(result.data ?? null)}`
    : `falhou: ${result?.reason ?? "sem motivo"}` +
      (result?.missing?.length ? ` (faltando: ${result.missing.join(", ")})` : "");
  return `${JSON.stringify(args ?? {})} → ${outcome}`;
}

function timelineItem({ kind, payload }) {
  if (kind.startsWith("tool:")) {
    const title = `Ferramenta ${kind.slice(5)}`;
    return { kind: "tool", title, detail: toolDetail(payload ?? undefined) };
  }
  if (kind === "phase_changed") {
    const title = `Fase: ${phaseLabel(payload?.from)} → ${phaseLabel(payload?.to)}`;
    return { kind: "phase", title, detail: "" };
  }
  if (kind === "turn_completed") {
    const ms = payload?.latency_ms;
    return { kind: "turn", title: "Turno concluído", detail: ms == null ? "" : formatMs(ms) };
  }
  if (kind === "guardrail_blocked") {
    const detail = [].concat(payload?.violations ?? []).join("; ");
    return { kind: "guardrail", title: "Guardrail bloqueou a resposta", detail };
  }
  if (kind === "decision") {
    const d = payload ?? {};
    const detail = `Regras: ${rulesText(d)} · Porque: ${whyText(d)}` +
      ` · Entradas: ${JSON.stringify(d.inputs ?? {})}`;
    return { kind: "decision", title: `Decisão: ${actionLabel(d.action)}`, detail };
  }
  return { kind: "event", title: kind, detail: JSON.stringify(payload ?? null) };
}

export const timeline = (events) => events.map(timelineItem);

export function usageTotals(usage) {
  const sum = (key) => usage.reduce((acc, row) => acc + row[key], 0);
  return {
    input: sum("input_tokens"),
    output: sum("output_tokens"),
    cacheRead: sum("cache_read_tokens"),
    cacheWrite: sum("cache_write_tokens"),
    costUsd: sum("cost_micro_usd") / 1e6,
  };
}

const CATEGORIES = {
  decision: "decision", phase_changed: "phase", turn_completed: "turn",
  guardrail_blocked: "guardrail",
};
const eventCategory = (kind) =>
  kind.startsWith("tool:") ? "tool" : (CATEGORIES[kind] ?? "other");

export const filterEvents = (events, filter) =>
  filter === "all" ? events : events.filter((e) => eventCategory(e.kind) === filter);

export const brDate = (iso) => iso.split("-").reverse().join("/");

export function shortcutTexts(debtor) {
  const identity = debtor
    ? [{ label: "Nascimento e CPF",
      text: `Nasci em ${brDate(debtor.birth_date)} e meu CPF começa com ${debtor.cpf_prefix}` }]
    : [];
  return [
    { label: "Sim, sou eu", text: "Sim, sou eu" },
    ...identity,
    { label: "Quanto eu devo?", text: "Quanto eu devo?" },
    { label: "Tá muito caro", text: "Tá muito caro" },
    { label: "200 por mês", text: "Consigo pagar 200 por mês" },
    { label: "À vista", text: "Prefiro à vista" },
    { label: "Pode fechar", text: "Sim, pode fechar" },
    { label: "Não reconheço", text: "Não reconheço essa dívida" },
    { label: "Falar com pessoa", text: "Quero falar com uma pessoa" },
    { label: "Não me procure", text: "Não me procure mais" },
  ];
}

export const costRows = (rows) => rows.map((r) => ({
  key: r.key, calls: r.calls, input: r.input_tokens, output: r.output_tokens,
  cost: formatUsd(r.cost_usd),
}));

export const totalsText = (t) =>
  `Tokens: ${t.input} entrada, ${t.output} saída, ${t.cacheRead} cache lido, ` +
  `${t.cacheWrite} cache gravado. Custo ${formatUsd(t.costUsd)}`;

export function traceSummary({ trace_id: id, events, usage }) {
  const lines = timeline(events).map((i) => `- ${i.title}${i.detail ? `: ${i.detail}` : ""}`);
  return [`Trace ${id}`, totalsText(usageTotals(usage)), ...lines].join("\n");
}

export const PANEL_MIN = 200;
export const CHAT_MIN = 320;

// width of a side panel while its edge is dragged; `other` is the opposite panel's width
export function panelWidth(panel, pointerX, shell, other) {
  const raw = panel === "sidebar" ? pointerX - shell.left : shell.right - pointerX;
  const max = shell.right - shell.left - other - CHAT_MIN;
  return Math.round(Math.max(PANEL_MIN, Math.min(raw, max)));
}
