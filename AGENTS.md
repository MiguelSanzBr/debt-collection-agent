# Agente de cobrança — regras para agentes de código

Pacote Python `collector` (`src/collector/`), Python 3.13, gerenciado com `uv`.

## Comandos

- `make test`: pytest (padrão `-m "not live"`, sem rede) e testes do frontend (`node --test`).
- `make lint`: `ruff check`, `ruff format --check`, `mypy --strict src/collector` e
  `mypy src/evals`.
- `make check`: lint + test + `scripts/render_docs.py --check`. Rodar antes de todo commit.
- `make cov`: testes com cobertura (linhas e ramos).

## Regras

- Identificadores em inglês; docs, prompts e falas do agente em PT-BR. Linha de 100 colunas.
- Commits: Conventional Commits em PT-BR, sem trailers e sem menção a IA. Cada ciclo TDD gera
  dois commits: `test(<escopo>): ...` (vermelho) e `feat|fix(<escopo>): ...` (verde).
- TDD: nenhum código de produção sem teste que falhou antes pelo motivo certo.
- Funções antes de classes; sem docstring que repete a assinatura; atalho com limite conhecido
  leva `# shortcut: <limite>, <quando evoluir>`.
- Dinheiro só como `Money` (centavos `int`); nas saídas das ferramentas, sempre `str(Money)`
  (`"R$ 1.234,56"`).
- Data e hora só via `collector.domain.clock`. Fuso de negócio `America/Sao_Paulo`. Prazos em
  anos são de calendário (`add_years`), nunca `365 × n` dias.
- Números de negócio só em `policies/retail/NNNN.yaml`; operacionais e metas só em
  `targets.yaml`.
- Testes sem rede: `pydantic_ai.models.ALLOW_MODEL_REQUESTS = False` em `tests/conftest.py`;
  testes com LLM real levam `@pytest.mark.live`.
- Modelos: `MODEL_INTERPRETER=anthropic:claude-haiku-5-5`; `MODEL_INTERPRETER_STRONG` e
  `MODEL_WRITER` = `anthropic:claude-opus-5-5`; `MODEL_DEBTOR_SIMULATOR` e `MODEL_JUDGE` =
  `local:gpt-oss-20b` (LM Studio, ver `docs/local-llm.md`). Nos evals, simulador
  `--simulator anthropic:claude-haiku-5-5`.
- Qualidade: `mypy --strict` em `src/collector`, `mypy` normal em `src/evals`; cobertura 100%
  (linhas e ramos) em `domain/`, ≥ 90% no total.
- `docs/internal/` fica fora do git (está no `.gitignore`).

## Mapa de pastas

- `src/collector/domain/`: regras puras (dinheiro, relógio, política, motor de decisão, fases).
- `src/collector/application/`: execução das decisões (proposta, acordo, cobrança).
- `src/collector/agent/`: intérprete, redator, negociador com ferramentas (D17), respostas padrão, guardrail e modo demonstração
  (as ferramentas só pedem ao motor; nenhuma define valor, ver D1).
- `src/collector/infra/`: banco, pagamento simulado, seed, configuração, migrações.
- `src/collector/observability/`: custos, logs com máscara, métricas, traces.
- `src/collector/voice/`: adaptador de voz.
- `src/evals/`: cenários, runner, checagens, oráculo, relatório, juiz em lote.
- `alembic/`: migrações do banco. `frontend/`: chat de teste. `ops/`: Prometheus e Grafana.
- `scripts/`: `render_docs.py` (números dos docs a partir da evidência), `e2e_conversations.py`
  (conversas completas contra o servidor local, com relatório) e `redteam_scan.py`
  (varredura de texto das respostas no red team).
- `prompts/`: prompts em PT-BR. `policies/`: políticas de negócio em YAML.
- `tests/{unit,contract,integration,evals}/`: testes por camada.
- `docs/`: arquitetura (`arquitetura.md`), fluxo de um turno (`fluxo.md`), decisões, evals,
  evidências, transcrições, voz, operação.
