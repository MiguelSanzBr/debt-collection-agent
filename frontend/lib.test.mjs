import assert from "node:assert/strict";
import { test } from "node:test";
import {
  OPENING_WHY, actionLabel, audioMime, authorLabel, blockReasons, brDate, costRows, filled, panelWidth, decisionText, filterEvents, formatMs,
  encodeWav, formatUsd, isDebtor, isSilent, sentences, turnMeta, paths, phaseLabel, shortcutTexts, timeline, traceSummary, usageTotals, voiceMeta,
  vadStep, voiceStatus,
} from "./lib.mjs";

test("paths builds the contract routes", () => {
  const p = paths("http://x");
  assert.equal(p.debtors, "http://x/debtors");
  assert.equal(p.conversations, "http://x/conversations");
  assert.equal(p.messages("c 1"), "http://x/conversations/c%201/messages");
  assert.equal(p.seed, "http://x/debug/seed");
  assert.equal(p.closeOpen("d 1"), "http://x/debug/debtors/d%201/close");
  assert.equal(p.traces(20), "http://x/debug/traces?limit=20");
  assert.equal(p.trace("t/1"), "http://x/debug/traces/t%2F1");
  assert.equal(p.conversation("c1"), "http://x/conversations/c1");
  assert.equal(p.costs("model"), "http://x/observability/costs?group_by=model");
  assert.equal(p.transcribe, "http://x/voice/transcribe");
  assert.equal(p.speak, "http://x/voice/speak");
});

test("audioMime picks the first format the browser records, Opus first", () => {
  assert.equal(audioMime(() => true), "audio/webm;codecs=opus");
  assert.equal(audioMime((m) => m.startsWith("audio/ogg")), "audio/ogg;codecs=opus");
  assert.equal(audioMime((m) => m === "audio/mp4"), "audio/mp4");
  assert.equal(audioMime(() => false), "");
});

test("voiceMeta shows the stage latency", () => {
  assert.equal(voiceMeta("STT", 1234), "voz · STT 1,2 s");
  assert.equal(voiceMeta("TTS", 480), "voz · TTS 480 ms");
});

test("phaseLabel covers every contract phase", () => {
  const labels = {
    OPENING: "Abertura",
    IDENTIFICATION: "Identificação",
    NEGOTIATION: "Negociando",
    AWAITING_CONFIRMATION: "Aguardando confirmação",
    AGREEMENT_CLOSED: "Acordo fechado",
    CALLBACK_SCHEDULED: "Retorno agendado",
    HUMAN_HANDOFF: "Transferido para humano",
    CLOSED: "Encerrada",
  };
  for (const [phase, label] of Object.entries(labels)) assert.equal(phaseLabel(phase), label);
  assert.equal(phaseLabel("NOVA"), "NOVA");
});

test("formatUsd uses comma and four decimals", () => {
  assert.equal(formatUsd(0.0123), "US$ 0,0123");
  assert.equal(formatUsd(0), "US$ 0,0000");
});

test("turnMeta counts tokens and shows the cost only when it is not zero", () => {
  const local = { cost_usd: 0, input_tokens: 3109, output_tokens: 140, latency_ms: 4000 };
  assert.equal(turnMeta(local), "3.249 tokens (3.109 entrada, 140 saída) · 4,0 s");
  const paid = { ...local, cost_usd: 0.0123 };
  assert.equal(turnMeta(paid), "3.249 tokens (3.109 entrada, 140 saída) · US$ 0,0123 · 4,0 s");
  assert.equal(turnMeta({ cost_usd: 0, latency_ms: 850 }), "0 tokens · 850 ms");
});

test("formatMs switches to seconds", () => {
  assert.equal(formatMs(850), "850 ms");
  assert.equal(formatMs(1234), "1,2 s");
});

test("timeline renders one item per event kind", () => {
  const items = timeline([
    {
      kind: "tool:verify_identity",
      payload: {
        args: { cpf: "123" },
        result: { ok: false, reason: "cpf_mismatch", missing: ["birth_date"] },
      },
    },
    {
      kind: "tool:get_debt",
      payload: { args: {}, result: { ok: true, data: { total: "R$ 10,00" } } },
    },
    { kind: "phase_changed", payload: { from: "OPENING", to: "NEGOTIATION" } },
    { kind: "turn_completed", payload: { latency_ms: 1500 } },
    { kind: "guardrail_blocked", payload: { violations: ["promessa_indevida", "ameaça"] } },
    { kind: "algo_novo", payload: { a: 1 } },
  ]);
  const kinds = items.map((i) => i.kind);
  assert.deepEqual(kinds, ["tool", "tool", "phase", "turn", "guardrail", "event"]);
  assert.equal(items[0].title, "Ferramenta verify_identity");
  assert.match(items[0].detail, /"cpf":"123"/);
  assert.match(items[0].detail, /falhou: cpf_mismatch/);
  assert.match(items[0].detail, /faltando: birth_date/);
  assert.match(items[1].detail, /ok/);
  assert.match(items[1].detail, /R\$ 10,00/);
  assert.equal(items[2].title, "Fase: Abertura → Negociando");
  assert.equal(items[3].detail, "1,5 s");
  assert.equal(items[4].detail, "promessa_indevida; ameaça");
  assert.equal(items[5].title, "algo_novo");
  assert.equal(items[5].detail, '{"a":1}');
});

test("usageTotals sums rows and converts micro dollars", () => {
  const t = usageTotals([
    { input_tokens: 100, output_tokens: 10, cache_read_tokens: 5, cache_write_tokens: 1,
      cost_micro_usd: 1500 },
    { input_tokens: 50, output_tokens: 20, cache_read_tokens: 0, cache_write_tokens: 2,
      cost_micro_usd: 500 },
  ]);
  assert.deepEqual(t, { input: 150, output: 30, cacheRead: 5, cacheWrite: 3, costUsd: 0.002 });
  const zero = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, costUsd: 0 };
  assert.deepEqual(usageTotals([]), zero);
});

const events = [
  { kind: "tool:get_debt", payload: {} },
  { kind: "phase_changed", payload: {} },
  { kind: "turn_completed", payload: {} },
  { kind: "guardrail_blocked", payload: {} },
  { kind: "algo_novo", payload: {} },
];

test("filterEvents keeps one category and all keeps everything", () => {
  assert.equal(filterEvents(events, "all").length, 5);
  assert.deepEqual(filterEvents(events, "tool").map((e) => e.kind), ["tool:get_debt"]);
  assert.deepEqual(filterEvents(events, "phase").map((e) => e.kind), ["phase_changed"]);
  assert.deepEqual(filterEvents(events, "turn").map((e) => e.kind), ["turn_completed"]);
  assert.deepEqual(filterEvents(events, "guardrail").map((e) => e.kind), ["guardrail_blocked"]);
});

test("shortcutTexts fills the identity line from the debtor", () => {
  const debtor = { birth_date: "1985-03-12", cpf_prefix: "123.456" };
  const shortcuts = shortcutTexts(debtor);
  const labels = shortcuts.map((s) => s.label).slice(0, 3);
  assert.deepEqual(labels, ["Sim, sou eu", "Nascimento e CPF", "Quanto eu devo?"]);
  assert.equal(shortcuts[1].text, "Nasci em 12/03/1985 e meu CPF começa com 123.456");
  assert.equal(shortcuts.length, 10);
  assert.equal(shortcuts.at(-1).text, "Não me procure mais");
});

test("shortcutTexts without debtor drops the identity line", () => {
  const shortcuts = shortcutTexts(null);
  assert.equal(shortcuts.length, 9);
  assert.ok(shortcuts.every((s) => s.label !== "Nascimento e CPF"));
});

test("costRows formats the cost endpoint rows", () => {
  const rows = costRows([
    { key: "opus", calls: 3, input_tokens: 1000, output_tokens: 200, cost_usd: 0.0123 },
  ]);
  assert.deepEqual(rows, [{ key: "opus", calls: 3, input: 1000, output: 200, cost: "US$ 0,0123" }]);
  assert.deepEqual(costRows([]), []);
});

test("traceSummary is a compact text with totals and timeline", () => {
  const text = traceSummary({
    trace_id: "t1",
    events: [{ kind: "phase_changed", payload: { from: "OPENING", to: "NEGOTIATION" } }],
    usage: [{ input_tokens: 10, output_tokens: 2, cache_read_tokens: 0, cache_write_tokens: 0,
      cost_micro_usd: 1230 }],
  });
  const lines = text.split("\n");
  assert.equal(lines[0], "Trace t1");
  assert.match(lines[1], /10 entrada, 2 saída/);
  assert.match(lines[1], /US\$ 0,0012/);
  assert.equal(lines[2], "- Fase: Abertura → Negociando");
});

test("blockReasons maps known codes to PT-BR and keeps unknown ones", () => {
  assert.equal(
    blockReasons(["no_eligible_debt", "outside_contact_window", "opt_out", "verification_locked",
      "below_min_delay", "prescribed"]),
    "Sem dívida elegível; Fora da janela de contato; Devedor pediu para não ser contatado; " +
      "Verificação bloqueada; Antes do intervalo mínimo entre contatos; Dívida prescrita",
  );
  assert.equal(
    blockReasons(["conversation_already_open"]),
    "Já existe uma conversa em andamento com este devedor. Abra-a em “Conversas desta sessão” ou clique em “Recriar dados” para começar do zero",
  );
  assert.equal(blockReasons(["x"]), "x");
  assert.equal(blockReasons([]), "motivo não informado");
});

test("isDebtor tells the debtor role from the agent role", () => {
  assert.equal(isDebtor("debtor"), true);
  assert.equal(isDebtor("agent"), false);
  assert.equal(isDebtor("user"), false);
});

test("timeline never throws on malformed events", () => {
  const kinds = ["tool:x", "phase_changed", "turn_completed", "guardrail_blocked", "algo_novo"];
  for (const kind of kinds) {
    for (const payload of [undefined, null, {}]) {
      const [item] = timeline([{ kind, payload }]);
      assert.equal(typeof item.title, "string");
      assert.equal(typeof item.detail, "string");
    }
  }
  const [single] = timeline([{ kind: "guardrail_blocked", payload: { violations: "ameaça" } }]);
  assert.equal(single.detail, "ameaça");
});

const ACTION_LABELS = {
  ask_identity: "Pedir identificação", identity_failed: "Identidade não confirmada",
  identity_locked: "Identidade bloqueada", close_third_party: "Encerrar com terceiro",
  present_offer: "Apresentar oferta", present_options: "Apresentar opções",
  floor_reached: "Piso atingido", propose: "Propor acordo", confirm: "Confirmar acordo",
  clarify: "Esclarecer", info: "Informar", handoff: "Passar para humano",
  callback: "Agendar retorno", opt_out: "Encerrar a pedido",
  closed: "Conversa já encerrada", counteroffer: "Contraproposta registrada",
  converse: "Conversa", resume: "Retomar negociação",
};

test("decisionText labels every engine action in PT-BR", () => {
  for (const [action, label] of Object.entries(ACTION_LABELS)) {
    assert.equal(actionLabel(action), label);
    const text = decisionText({ action, rule_ids: ["R14", "R2"], explanation: "porque sim" });
    assert.equal(text, `Ação: ${label} · Regras: R14, R2 · Porque: porque sim`);
  }
});

test("decisionText falls back to the raw action and tolerates missing parts", () => {
  assert.equal(decisionText({ action: "novo", rule_ids: [], explanation: "" }),
    "Ação: novo · Regras: nenhuma · Porque: sem explicação");
  assert.equal(decisionText({}), "Ação: - · Regras: nenhuma · Porque: sem explicação");
});

test("timeline renders a decision event with action, rules, explanation and inputs", () => {
  const payload = { action: "present_options", rule_ids: ["R14"], explanation: "x",
    inputs: { turn: 3 } };
  const [item] = timeline([{ kind: "decision", payload }]);
  assert.equal(item.kind, "decision");
  assert.equal(item.title, "Decisão: Apresentar opções");
  assert.equal(item.detail, 'Regras: R14 · Porque: x · Entradas: {"turn":3}');
  assert.deepEqual(filterEvents([{ kind: "decision" }, { kind: "turn_completed" }], "decision"),
    [{ kind: "decision" }]);
  assert.equal(timeline([{ kind: "decision", payload: null }])[0].kind, "decision");
});

test("OPENING_WHY explains the fixed greeting", () => {
  assert.equal(OPENING_WHY,
    "Por quê: mensagem de abertura padrão (template versionado, sem LLM)");
});

test("authorLabel names who wrote each bubble", () => {
  assert.equal(authorLabel("debtor"), "Você (devedor)");
  assert.equal(authorLabel("agent"), "Agente");
});

test("brDate shows ISO dates the way the debtor types them", () => {
  assert.equal(brDate("1985-03-12"), "12/03/1985");
});

test("filled keeps only the signals the interpreter actually read", () => {
  const signals = { intent: "prefer_installments", down_payment: "800", vulnerability: null, reason: "" };
  assert.deepEqual(filled(signals), { intent: "prefer_installments", down_payment: "800" });
  assert.deepEqual(filled(null), {});
});

test("panelWidth follows the pointer and keeps room for the chat", () => {
  const shell = { left: 0, right: 1600 };
  // the sidebar grows from the left edge, the console from the right edge
  assert.equal(panelWidth("sidebar", 420, shell, 380), 420);
  assert.equal(panelWidth("dev", 1000, shell, 300), 600);
  assert.equal(panelWidth("sidebar", 50, shell, 380), 200); // minimum
  assert.equal(panelWidth("dev", 100, shell, 300), 980); // the chat keeps 320 px
});

test("isSilent drops a recording with no speech, Whisper would invent text for it", () => {
  const rate = 16000;
  assert.equal(isSilent(new Float32Array(rate).fill(0.003), rate), true);
  assert.equal(isSilent(new Float32Array(0), rate), true);
  const speech = new Float32Array(rate);
  speech.fill(0.2, 8000, 8800); // 50 ms de fala no meio de 1 s de silêncio
  assert.equal(isSilent(speech, rate), false);
});

test("encodeWav writes 16-bit mono PCM the Voicebox decoder reads (it cannot open WebM)", () => {
  const wav = new DataView(encodeWav(new Float32Array([0, 1, -1, 2]), 16000));
  const text = (at) => String.fromCharCode(...[0, 1, 2, 3].map((i) => wav.getUint8(at + i)));
  assert.equal(text(0), "RIFF");
  assert.equal(text(8), "WAVE");
  assert.equal(text(36), "data");
  assert.equal(wav.getUint32(4, true), 36 + 8);
  assert.equal(wav.getUint16(22, true), 1); // mono
  assert.equal(wav.getUint32(24, true), 16000);
  assert.equal(wav.getUint16(34, true), 16);
  assert.equal(wav.getUint32(40, true), 8);
  assert.deepEqual([44, 46, 48, 50].map((at) => wav.getInt16(at, true)), [0, 32767, -32768, 32767]);
});

test("sentences splits a reply so the first one is spoken while the rest is generated", () => {
  const reply = "Obrigada, identidade confirmada! Falo em nome de Loja (CNPJ 12.345.678/0001-90). " +
    "A dívida está assim: R$ 1.153,33.\nQual prefere?  ";
  assert.deepEqual(sentences(reply), [
    "Obrigada, identidade confirmada!", "Falo em nome de Loja (CNPJ 12.345.678/0001-90).",
    "A dívida está assim: R$ 1.153,33.", "Qual prefere?",
  ]);
  assert.deepEqual(sentences("Pix copia e cola: 00020126580014br.gov.bcb.pix0136abc"),
    ["Pix copia e cola: 00020126580014br.gov.bcb.pix0136abc"]);
  assert.deepEqual(sentences("  "), []);
});

test("voiceStatus says what the voice module is doing, the debtor's own turn first", () => {
  assert.equal(voiceStatus({}), "Abra uma conversa para começar");
  const open = { open: true };
  assert.equal(voiceStatus(open), "Segure o microfone para falar (ou toque para gravar)");
  assert.equal(voiceStatus({ ...open, recording: true, speaking: true }),
    "Ouvindo… envio quando você parar de falar");
  assert.equal(voiceStatus({ ...open, recording: true, holding: true }),
    "Ouvindo… solte para enviar");
  assert.equal(voiceStatus({ ...open, transcribing: true }), "Transcrevendo…");
  assert.equal(voiceStatus({ ...open, waiting: true }), "Agente pensando…");
  assert.equal(voiceStatus({ ...open, speaking: true }), "Agente falando… toque para responder");
});

// Alimenta o detector com um RMS por janela de 50 ms; devolve o estado e o instante final.
function feed(steps, state = null, now = 0) {
  for (const [rms, ms] of steps) {
    for (let t = 0; t < ms; t += 50, now += 50) state = vadStep(state, rms, now);
  }
  return { state, now };
}

test("vadStep ends the turn after 800 ms of silence that follows speech", () => {
  const { state } = feed([[0.004, 300], [0.1, 600], [0.004, 750]]);
  assert.equal(state.done, false);
  assert.equal(vadStep(state, 0.004, state.quietSince + 800).done, true);
});

test("vadStep: a short pause between words does not end the turn", () => {
  const { state } = feed([[0.004, 300], [0.1, 400], [0.004, 600], [0.1, 300], [0.004, 700]]);
  assert.equal(state.done, false);
});

test("vadStep never ends a turn with no speech, so silence and noise wait for the button", () => {
  assert.equal(feed([[0.004, 300], [0.004, 3000]]).state.done, false);
  // sala barulhenta: o limiar sobe para 3× o ruído medido, e o ruído sozinho não conta como fala
  assert.equal(feed([[0.03, 300], [0.06, 1000], [0.03, 2000]]).state.done, false);
  assert.equal(feed([[0.03, 300], [0.2, 600], [0.03, 900]]).state.done, true);
});
