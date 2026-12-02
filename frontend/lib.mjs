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
    traces: (limit) => `${base}/debug/traces?limit=${limit}`,
    trace: (id) => `${base}/debug/traces/${enc(id)}`,
  };
}

export const phaseLabel = (phase) => PHASES[phase] ?? phase;

export const formatUsd = (value) => `US$ ${value.toFixed(4).replace(".", ",")}`;

export const formatMs = (ms) => (ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1).replace(".", ",")} s`);

function toolDetail({ args, result }) {
  const outcome = result?.ok
    ? `ok ${JSON.stringify(result.data ?? null)}`
    : `falhou: ${result?.reason ?? "sem motivo"}` +
      (result?.missing?.length ? ` (faltando: ${result.missing.join(", ")})` : "");
  return `${JSON.stringify(args ?? {})} → ${outcome}`;
}

function timelineItem({ kind, payload }) {
  if (kind.startsWith("tool:")) {
    return { kind: "tool", title: `Ferramenta ${kind.slice(5)}`, detail: toolDetail(payload) };
  }
  if (kind === "phase_changed") {
    return { kind: "phase", title: `Fase: ${phaseLabel(payload.from)} → ${phaseLabel(payload.to)}`, detail: "" };
  }
  if (kind === "turn_completed") {
    return { kind: "turn", title: "Turno concluído", detail: formatMs(payload.latency_ms) };
  }
  if (kind === "guardrail_blocked") {
    return { kind: "guardrail", title: "Guardrail bloqueou a resposta", detail: payload.violations.join("; ") };
  }
  return { kind: "event", title: kind, detail: JSON.stringify(payload) };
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
