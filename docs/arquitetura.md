# Arquitetura

Onde fica cada coisa e por que está lá. O passo a passo de um turno está em
[`fluxo.md`](fluxo.md); o porquê de cada escolha, em [`DECISOES.md`](DECISOES.md).

## Em uma frase

**O LLM conversa; quem decide é código.** Por padrão, uma assistente conversa desde a primeira
resposta e chama ferramentas, e cada ferramenta é um pedido ao motor de decisão (código puro), que
grava a decisão; o guardrail (código) confere a resposta (D17). No modo `pipeline`, cada mensagem
passa por intérprete (LLM) → motor → aplicação e auditoria → redator (LLM) → guardrail. Dinheiro,
identidade e confirmação de acordo nunca dependem do texto do LLM.

## Camadas

```mermaid
flowchart TB
  subgraph Entradas
    CLI["cli.py<br/>collector chat · seed · serve · eval"]
    API["api.py<br/>FastAPI + chat de teste (frontend/)"]
    VOZ["voice/<br/>adaptador de voz"]
    EVALS["src/evals/<br/>runner de cenários"]
  end
  TURN["turn.py · TurnService<br/>orquestra o turno, trava por conversa, R25"]
  subgraph Agente["agent/ (LLM, sem poder de decisão)"]
    INT["interpreter.py<br/>mensagem → Signals"]
    WRI["writer.py<br/>fatos → texto"]
    GUA["guardrails.py<br/>confere texto × fatos"]
    REP["replies.py<br/>texto padrão por ação"]
    DEMO["demo.py<br/>modelo sem rede (sem chave)"]
  end
  subgraph Dominio["domain/ (código puro, sem I/O)"]
    ENG["engine.py · decide()<br/>Signals + estado → Decision"]
    OFF["offers.py<br/>escada de ofertas, validação, resumo"]
    POL["policy.py<br/>lê policies/retail/NNNN.yaml"]
    PHA["phases.py<br/>máquina de estados"]
    ELI["eligibility.py<br/>R1–R4"]
    MON["money.py · clock.py · dates.py"]
  end
  APP["application/actions.py · apply()<br/>grava proposta, acordo, Pix, eventos"]
  subgraph Infra["infra/"]
    SQL["sql_store.py<br/>SQLite ou Postgres"]
    PAY["payment.py<br/>Pix simulado"]
  end
  OBS["observability/<br/>custo, logs mascarados, métricas, traces"]

  CLI & API & VOZ & EVALS --> TURN
  TURN --> INT --> ENG
  ENG --> OFF --> POL
  ENG --> PHA
  TURN --> APP --> SQL
  APP --> PAY
  TURN --> WRI --> GUA
  GUA -. "reprovado" .-> REP
  TURN --> OBS
```

**Regra de dependência:** `domain/` não importa nada de fora dele. Ele fala com o banco só pela
interface `Store` (`domain/ports.py`), que `infra/sql_store.py` implementa. Por isso o motor é
testado sem banco, sem rede e sem LLM, com cobertura de 100% (linhas e ramos).

## Onde fica cada coisa

| Pergunta | Onde olhar |
|---|---|
| Quem decide o que o agente faz? | `src/collector/domain/engine.py` → `decide()` |
| Quais são as ações possíveis? | `engine.py` → `class Action` (pedir identidade, apresentar oferta, propor, confirmar, encaminhar…) |
| Quanto de desconto e quantas parcelas pode? | `policies/retail/0001.yaml` (números) e `domain/offers.py` (escada, R14–R17) |
| Como a dívida é atualizada (multa, juros)? | `domain/offers.py` e a política (`late_fee`, `monthly_interest`) |
| Quem pode ser cobrado e quando? | `domain/eligibility.py` (R1 atraso, R2 prescrição, R3 janela, R4 opt-out) |
| Quais fases a conversa tem? | `domain/phases.py` (`Phase`, `Trigger`, `TRANSITIONS`) |
| Como a mensagem do devedor vira dado? | `agent/interpreter.py` + `domain/signals.py` (`Signals`, `Intent`) |
| Como o atendimento vira conversa? | `agent/negotiator.py`: ferramentas que chamam `decide()`/`apply()`; prompt em `prompts/negotiator/`; `turn.py` → `_negotiate()` (D17) |
| E se o devedor propõe algo fora da política? | `engine.py` → `_counteroffer()` (R28): oferece o mais próximo e, se ele insistir, registra para a equipe; a conversa segue |
| Como a resposta é escrita? | `agent/writer.py`; prompt em `prompts/writer/` |
| O que impede o LLM de inventar valor ou canal? | `agent/guardrails.py` → `check_reply()` |
| E se o redator falhar ou for reprovado? | `agent/replies.py` → `template_reply()`; por último `SAFE_REPLY` |
| Onde ficam os prompts? | `prompts/<papel>/NNNN_<nome>.md`, versionados como migrations (D8) |
| O que é gravado no banco? | `infra/sql_store.py`; migrações em `alembic/versions/` |
| Como sai o código Pix? | `application/actions.py` → `_confirm()`; Pix simulado em `infra/payment.py` |
| Quando o acordo fica ativo? | `POST /payments/webhook` em `api.py` (R20) |
| Qual modelo roda em cada papel? | `llm.py` → `route()`; nomes em `.env` / `settings.py` |
| Limites de tempo, custo e turnos? | `targets.yaml` (`runtime`), aplicados em `turn.py` (R25) |
| Quanto custou cada turno? | `observability/usage.py` e `cost.py`; tabela `usage` |
| Como CPF e telefone saem do log? | `observability/redaction.py` (R9, D16) |
| Como rodar sem chave de API? | `bootstrap.py` troca para `agent/demo.py` quando falta `ANTHROPIC_API_KEY` |
| Como os evals funcionam? | `src/evals/` (cenários em YAML, `checks.py`, `oracle.py`, `run.py`); método em `docs/evals/README.md` |
| De onde saem os números do README? | `scripts/render_docs.py`, a partir de `docs/evidence/evals/` |

## Pastas, arquivo a arquivo

**`src/collector/`** (o agente)
- `turn.py`: `TurnService.open()` abre a conversa; `handle()` roda um turno inteiro.
- `api.py`: rotas HTTP (`/conversations`, `/messages`, `/decisions`, `/payments/webhook`,
  `/observability/costs`, `/metrics`) e o chat de teste em `/` e `/log` (só com
  `SANDBOX_UI_ENABLED=true`).
- `cli.py`: `collector seed`, `chat`, `serve`, `costs`, `eval`, `judge-batch`.
- `bootstrap.py`: monta o `Container` (configuração, banco, política, relógio, `TurnService`).
- `settings.py`: variáveis de ambiente. `llm.py`: modelo por papel. `prompts.py`: carrega o prompt
  pela versão. `versioning.py`: confere `versions.lock` (prompts e política publicados não mudam).

**`src/collector/domain/`** (regras puras)
- `engine.py`: `decide()`, ações, fatos liberados por ação, normalização de data e CPF.
- `offers.py`: opções à vista e parceladas, degraus, `validate()` (R16), `summary()` (R11).
- `policy.py`, `eligibility.py`, `phases.py`, `signals.py`, `agreements.py` (quebra de acordo, R21).
- `money.py` (centavos), `installments.py` (parcelas sem juros ou Tabela Price), `clock.py` e `dates.py` (fuso de São
  Paulo, dias úteis), `models.py` (entidades), `ports.py` (interface `Store`).

**`src/collector/agent/`** (LLM sem poder de decisão)
- `interpreter.py`: modelo barato; escala para o forte se a saída for inválida ou `other`.
- `writer.py`: escreve só com os fatos liberados pela decisão.
- `guardrails.py`: valores, percentuais, datas, canais de pagamento, links e afirmação de acordo
  conferidos contra os fatos; léxico de pressão (R10); ação dita sem a decisão e texto em laço.
- `negotiator.py`: a assistente da negociação e suas ferramentas; cada uma vira `Signals` para o
  motor (D17).
- `replies.py`: texto padrão por ação. `demo.py`: modelo por palavras-chave, sem rede (também
  chama as ferramentas do negociador).

**`src/collector/application/actions.py`**: `build_state()` monta o estado do motor;
`apply()` executa a decisão (fase, tentativas, proposta, acordo, Pix, auditoria).

**`src/collector/infra/`**: `sql_store.py` (tabelas `debtors`, `debts`, `conversations`,
`messages`, `events`, `proposals`, `agreements`, `usage`, `decisions`), `payment.py`, `seed.py`
(devedores d1–d10), `migrations.py`.

**`src/collector/observability/`**: `cost.py` (preço por modelo), `usage.py` (tokens por turno),
`redaction.py` (máscaras), `logging.py`, `metrics.py` (Prometheus), `tracing.py` (OpenTelemetry).

**`src/collector/voice/`**: adaptador de voz (números por extenso, sessão). Ver `docs/voz.md`.

**Fora de `src/`**
- `policies/retail/0001.yaml`: todos os números de negócio. `targets.yaml`: limites e metas.
- `prompts/`: abertura, intérprete, redator, simulador de devedor, juiz.
- `frontend/`: chat de teste (`index.html`, `app.mjs`, `lib.mjs`) e página de fluxo (`log.*`).
- `src/evals/`: cenários (`scenarios/*.yaml`), runner, checagens, oráculo independente, relatório.
- `tests/`: `unit/`, `contract/`, `integration/`, `evals/`, mais `test_docs.py` (toda regra R
  tem teste).
- `alembic/`, `ops/` (Prometheus, Grafana), `docker-compose*.yml`, `scripts/`.

## Garantias e onde elas moram

| Garantia | Mecanismo | Arquivo |
|---|---|---|
| Nada de valor antes da identidade (R6) | o motor só libera fatos de dívida depois de `identity_verified` | `engine.py` |
| Desconto nunca vem do devedor (R24) | `Signals` não tem campo de desconto | `signals.py` |
| Oferta sempre dentro da política (R16) | toda opção passa por `validate()` | `offers.py` |
| Acordo só com "sim" literal (R19) | trecho citado precisa estar na mensagem, em turno posterior, na validade | `engine.py` → `_confirm()` |
| Texto não inventa valor, canal, data ou acordo | `check_reply()` contra os fatos; falha → texto padrão | `guardrails.py`, `turn.py` |
| Turno nunca fica sem resposta (R25) | timeout, teto de custo e de turnos; qualquer erro vira encaminhamento a humano | `turn.py` |
| Duas abas não fecham dois acordos | trava por conversa, índice único e `FOR UPDATE` no Postgres | `turn.py`, `sql_store.py` |
| Auditoria de cada decisão | ação, regras, explicação, entradas e fatos na tabela `decisions` | `actions.py` |
| Contraproposta fora da política não vira preço (R28) | o motor oferece o mais próximo ou registra para a equipe | `engine.py` |
