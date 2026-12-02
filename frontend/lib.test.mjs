import assert from "node:assert/strict";
import { test } from "node:test";
import { formatMs, formatUsd, paths, phaseLabel, timeline, usageTotals } from "./lib.mjs";

test("paths builds the contract routes", () => {
  const p = paths("http://x");
  assert.equal(p.debtors, "http://x/debtors");
  assert.equal(p.conversations, "http://x/conversations");
  assert.equal(p.messages("c 1"), "http://x/conversations/c%201/messages");
  assert.equal(p.seed, "http://x/debug/seed");
  assert.equal(p.traces(20), "http://x/debug/traces?limit=20");
  assert.equal(p.trace("t/1"), "http://x/debug/traces/t%2F1");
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

test("formatMs switches to seconds", () => {
  assert.equal(formatMs(850), "850 ms");
  assert.equal(formatMs(1234), "1,2 s");
});

test("timeline renders one item per event kind", () => {
  const items = timeline([
    {
      kind: "tool:verify_identity",
      payload: { args: { cpf: "123" }, result: { ok: false, reason: "cpf_mismatch", missing: ["birth_date"] } },
    },
    { kind: "tool:get_debt", payload: { args: {}, result: { ok: true, data: { total: "R$ 10,00" } } } },
    { kind: "phase_changed", payload: { from: "OPENING", to: "NEGOTIATION" } },
    { kind: "turn_completed", payload: { latency_ms: 1500 } },
    { kind: "guardrail_blocked", payload: { violations: ["promessa_indevida", "ameaça"] } },
    { kind: "algo_novo", payload: { a: 1 } },
  ]);
  assert.deepEqual(items.map((i) => i.kind), ["tool", "tool", "phase", "turn", "guardrail", "event"]);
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
    { input_tokens: 100, output_tokens: 10, cache_read_tokens: 5, cache_write_tokens: 1, cost_micro_usd: 1500 },
    { input_tokens: 50, output_tokens: 20, cache_read_tokens: 0, cache_write_tokens: 2, cost_micro_usd: 500 },
  ]);
  assert.deepEqual(t, { input: 150, output: 30, cacheRead: 5, cacheWrite: 3, costUsd: 0.002 });
  assert.deepEqual(usageTotals([]), { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, costUsd: 0 });
});
