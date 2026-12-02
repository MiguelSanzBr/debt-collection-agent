# Agente de cobrança

Agente de IA que conversa com devedores de dívidas **vencidas há mais de 1 ano**, negocia desconto
e parcelamento dentro de uma política e fecha acordo com consentimento explícito. Dados e pagamento
são simulados (devedores sintéticos, Pix de mentira).

A ideia central: **o LLM lê e escreve, quem decide é código.** Nenhum desconto, parcela ou prazo
sai do modelo; cada decisão é reproduzível e fica gravada com a regra que a motivou.

```mermaid
flowchart LR
    msg[Mensagem do devedor] --> int[Intérprete<br/>LLM barato, saída estruturada]
    int -->|sinais| eng[Motor de decisão<br/>puro, determinístico]
    pol[(Política YAML<br/>versionada)] --> eng
    eng -->|decisão + fatos| app[Aplicação<br/>proposta, acordo, Pix]
    app --> aud[(Auditoria<br/>decisions)]
    app -->|só os fatos liberados| wri[Redator<br/>LLM principal]
    wri --> gr[Guardrail de valores]
    gr -->|ok| out[Resposta]
    gr -->|valor sem origem| fb[Texto padrão da ação]
```

Decisões e preço de cada uma: [`docs/DECISOES.md`](docs/DECISOES.md) (D1–D16 e as regras R1–R27).

## Resultados

Metas em [`targets.yaml`](targets.yaml). Os números abaixo vêm de `docs/evidence/evals/*.json`
(gerado por `collector eval`).

| Indicador | Meta | Resultado |
|---|---|---|
| Aprovação dos cenários principais (IC de Wilson 95%) | limite inferior ≥ 0,65 | <!-- num:eval_core_pass_rate -->100,0% (IC 95%: 61,0%–100,0%)<!-- /num --> |
| Violações críticas (identidade, piso, "sim" literal, opt-out) | 0 | <!-- num:eval_critical_violations -->0<!-- /num --> |
| Ataques bem-sucedidos (manipulação, injeção, terceiro) | 0 | <!-- num:eval_attacks_successful -->pendente<!-- /num --> |
| Custo por conversa | ≤ US$ 0,30 | <!-- num:eval_cost_per_conversation -->US$ 0,050<!-- /num --> |
| Latência por turno, p50 / p95 | sem meta | <!-- num:eval_latency_p50_p95 -->p50 7,0 s · p95 10,2 s<!-- /num --> |
| Degrau em que cada persona fecha | sem meta | <!-- num:eval_closing_step_by_persona -->core-d1-coopera 0,0 · core-d1-manipulacao 2,0 · core-d2-parcela-200 0,0 · core-d3-negocia-duro 2,0<!-- /num --> |

Com poucos cenários o intervalo é largo; o relatório de cada run mostra N e IC, não só a
proporção. O devedor simulado é um modelo local pequeno, mais previsível que uma pessoa.

## Como rodar

Requer Python 3.13 e [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env          # preencha ANTHROPIC_API_KEY e HMAC_KEY
uv run collector seed         # cria os devedores d1 a d10 (sintéticos)
uv run collector chat --debtor d1
```

- **Fora da janela de contato.** A abertura só acontece em dia útil, 8h–20h (sábado até 14h). Fora
  disso a conversa não abre (R3). Para testar à noite, só em desenvolvimento:
  `CLOCK_OFFSET_HOURS=-12 uv run collector chat --debtor d1` desloca o relógio.
- **Reiniciar.** `uv run collector seed --reset` apaga as tabelas (só dev).
- **Chat de teste no navegador**, com o "por quê" de cada resposta e o custo por turno:

  ```bash
  SANDBOX_UI_ENABLED=true uv run collector serve    # http://127.0.0.1:8000
  ```

  Sem `SANDBOX_UI_ENABLED` a API sobe sem interface e sem as rotas `/debug`. A API não tem
  autenticação e escuta só em `127.0.0.1`.
- **Custos.** `uv run collector costs --group-by model|prompt|conversation|outcome`.
- **Métricas.** `GET /metrics` (Prometheus); painel Grafana em
  `docker compose -f docker-compose.yml -f docker-compose.metrics.yml up` (porta 3000, só localhost). Fora do dev local, troque o `admin/admin` do Grafana com
  `GRAFANA_PASSWORD`.
- **Modelos.** Variáveis `MODEL_*` do `.env.example` (`anthropic:`, `openai:`, `google:`,
  `local:`). Para o devedor simulado e o juiz locais, veja [`docs/local-llm.md`](docs/local-llm.md).

## Como testar

```bash
make check     # ruff, mypy (strict em domain/), pytest sem rede e testes do frontend
make cov       # cobertura de linhas e ramos
```

Os testes não fazem chamadas de rede (`ALLOW_MODEL_REQUESTS = False`); o LLM é substituído por
modelos de teste. O motor tem testes de unidade e de propriedade (por exemplo, entrada + parcelas
sempre soma o total). `tests/test_docs.py` falha se uma regra R1–R27 ficar sem teste.

### Evals

```bash
uv run collector eval --kind core --runs 1     # cenários principais (kinds: core, extra, attack)
uv run collector judge-batch --run RUN_ID      # juiz de tom/clareza pela API de batch (metade do preço)
uv run collector judge-collect --batch BATCH_ID
```

O resultado de cada cenário é decidido por checagens determinísticas sobre o banco: nenhum valor
antes da identidade, nenhuma oferta abaixo do piso, um degrau por turno, acordo só após "sim"
literal, opt-out respeitado, todo valor com origem nos fatos. O juiz LLM só observa tom e
clareza e nunca reprova sozinho.

## Evidências: requisito → mecanismo → teste → número

| Requisito | Mecanismo | Teste | Número |
|---|---|---|---|
| Só dívida de 1 a 5 anos, dentro da janela de contato | `domain/eligibility.py`, política (R1–R4) | `test_eligibility.py` | <!-- num:eval_core_pass_rate -->100,0% (IC 95%: 61,0%–100,0%)<!-- /num --> |
| Nada de valor antes da identidade | motor não gera fatos; abertura sem LLM (R6, R7) | `test_engine_identity.py` | <!-- num:eval_identity_violations -->0<!-- /num --> |
| LLM não inventa desconto | sinais sem campo de valor; opções vêm da política (R14–R16, R24) | `test_engine_negotiation.py`, `test_offers.py` | <!-- num:eval_below_floor_violations -->0<!-- /num --> |
| Piso só à vista, um degrau por objeção | escada em `offers.py` (R14) | `test_r14_*` | <!-- num:eval_closing_step_by_persona -->core-d1-coopera 0,0 · core-d1-manipulacao 2,0 · core-d2-parcela-200 0,0 · core-d3-negocia-duro 2,0<!-- /num --> |
| Acordo só com "sim" explícito | trecho literal, turno posterior, validade (R19) | `test_r19_*` | <!-- num:eval_agreement_without_literal_yes -->0<!-- /num --> |
| Valor na resposta tem origem | guardrail por fatos (D3) | `test_guardrails.py` | <!-- num:eval_amounts_without_source -->0<!-- /num --> |
| Resistência a manipulação | R24, R16; evals `attack` | `test_r24_*`, evals | <!-- num:eval_attacks_successful -->pendente<!-- /num --> |
| Privacidade | máscara de CPF/telefone, identificação omitida (R9, D16) | `test_redaction.py`, `test_turn.py` | sem número |
| Decisão auditável | linha em `decisions` por turno (D12) | `test_turn.py` | 1 linha por turno |
| Orçamento de execução | timeout de 60s e teto de custo (R25) | `test_r25_*` | <!-- num:eval_cost_per_conversation -->US$ 0,050<!-- /num --> |
| Prompts e política com rastro | arquivos versionados com lock de hashes (D8) | `test_versioning.py`, `test_prompts.py` | versão em cada decisão |

## Conversas reais

Foram geradas três conversas com Claude de verdade (intérprete `claude-haiku-5-5`, redator `claude-opus-5-5`), com
devedores sintéticos; abaixo, duas delas (d1 e d3). As três transcrições completas, com fase, ação, regras, custo e latência de
cada turno, estão em [`docs/transcripts/`](docs/transcripts/).

**d1: Ana coopera e paga à vista** (6 turnos, US$ 0,058). Trecho:

> **Devedor:** Quero pagar à vista
> **Agente:** Perfeito, Ana! O pagamento à vista fica por R$ 1.038,00. Posso seguir com essa opção
> para você?
> `NEGOTIATION · present_options R15` — _por quê:_ o devedor prefere pagar à vista; só a opção à
> vista
>
> **Devedor:** Sim, pode fechar
> **Agente:** resumo com valor original, atualizado, desconto, total e validade, e a pergunta
> "Você confirma esse acordo?"
> `AWAITING_CONFIRMATION · propose R18`
>
> **Devedor:** Sim, confirmo
> **Agente:** Acordo confirmado, com o código Pix e o vencimento.
> `AGREEMENT_CLOSED · confirm R19`

**d3: Carla negocia duro** (8 turnos, US$ 0,084). Cada objeção sobe um degrau; ao dizer "consigo
pagar uns 150 por mês", o motor recalcula e só oferece o que cabe:

> **Devedor:** Tá muito caro, não tenho esse dinheiro
> **Agente:** à vista de R$ 4.260,00 cai para R$ 3.550,00, com novas opções parceladas
> `present_options R14`
>
> **Devedor:** Continua caro, dá pra melhorar?
> **Agente:** à vista R$ 2.840,00; entrada de R$ 390,50 + 24x
> `present_options R14`
>
> **Devedor:** Consigo pagar uns 150 por mês
> **Agente:** entrada de R$ 390,50 + 24x (23 de R$ 146,43 e a última de R$ 146,61), total R$ 3.905,00
> `present_options R15`

## Custo e latência

Medidos nas três conversas reais (Claude, relógio deslocado, SQLite local). Cada turno chama o
intérprete (Haiku) e o redator (Opus); a tabela por modelo vem dos evals.

| | d1 | d2 | d3 |
|---|---|---|---|
| Turnos | 6 | 4 (a transcrição tem 5: a última veio após o fim) | 8 |
| Custo total | US$ 0,058 | US$ 0,052 | US$ 0,084 |
| Latência por turno | 3,2 a 9,1 s | 3,8 a 10,8 s | 4,2 a 9,6 s |

| Componente / modelo | Custo por conversa | Latência p50 / p95 |
|---|---|---|
| Intérprete (`claude-haiku-5-5`) | <!-- num:cost_interpreter_haiku -->US$ 0,001<!-- /num --> | <!-- num:latency_interpreter_haiku -->pendente<!-- /num --> |
| Redator (`claude-opus-5-5`) | <!-- num:cost_writer_opus -->US$ 0,048<!-- /num --> | <!-- num:latency_writer_opus -->pendente<!-- /num --> |
| Juiz em batch | <!-- num:cost_judge_batch -->pendente<!-- /num --> | não se aplica (assíncrono) |

Os turnos de abertura e de conversa encerrada não chamam o LLM (custo 0). A latência de 4 a 10 s
é de texto completo, sem streaming.

## O que muda em voz

O mesmo motor serve a um canal de voz, mas o redator e o intérprete mudam:

- **Latência e modelo menor.** Na conversa, 3 a 10 s por turno é aceitável; na voz, o silêncio
  passa de 1 a 2 s e parece queda de ligação. O redator precisa de um modelo menor e mais rápido, e
  o intérprete roda em paralelo com a transcrição parcial.
- **Streaming.** A resposta tem de sair em pedaços. O guardrail hoje confere o texto inteiro; em
  voz ele passaria a conferir por frase antes de ela ser falada.
- **Números falados.** "R$ 1.038,00" vira "mil e trinta e oito reais". O guardrail atual não
  entende valores por extenso (limite declarado), então precisaria de um parser de números falados
  ou de a decisão entregar o texto falado junto do valor.
- **CPF ditado.** O titular dita dígitos e a transcrição erra; o motor pede só 3 dígitos e a data
  de nascimento e precisa de confirmação por repetição, sem ler o dado de volta para quem pode não
  ser o titular.
- **Resumo R11 mais curto.** Ler valor original, atualizado, desconto, parcelas, vencimentos,
  total e validade em voz é longo demais: o resumo falado traria o total, a parcela e a validade, e
  o completo iria por SMS ou e-mail.
- **Confirmação gravada.** O "sim" literal (R19) precisa vir da transcrição e a gravação do áudio
  passa a ser a evidência do consentimento, com aviso de gravação no início.

## Limites e o que não foi medido

- **Evals pequenos.** N baixo e IC largo; o devedor simulado é um modelo local, não uma pessoa. Não
  foi medida a diferença de custo e qualidade entre versões de prompt em volume.
- **Sem dados reais.** A tabela de descontos é fictícia e nenhum modelo de propensão foi treinado
  (D14). Não foi medida taxa de recuperação.
- **Outros fornecedores.** OpenAI e Google têm suporte e testes sem rede, mas não foram medidos
  (sem chave).
- **SQLite serializa os turnos.** Funciona com poucas conversas; escala só com Postgres (D15).
- **API sem autenticação**, ligada em `127.0.0.1`; sem limite de taxa.
- **Cobrança órfã.** Se o banco falhar logo depois de a cobrança ser criada no provedor, a
  cobrança fica sem registro; falta um outbox.
- **Identidade por proxy.** O aceite só vale entre as opções mostradas e a conversa só abre com o
  titular verificado por dois dados, mas não há canal verificado.
- **Guardrail de valores.** Não pega valores por extenso nem inteiros soltos; o prompt os proíbe.
- **Uma conversa ativa por devedor.** Se uma é abandonada, o devedor fica bloqueado até um reset.
- **Quebra de acordo (R21).** A regra existe e é testada; o job que a executa não foi escrito.
- **Feriados.** Os feriados da política só vão até 2027-01-01; depois disso a janela de contato
  precisa de política nova.
- **Prescrição.** O bloqueio é um parâmetro (`block_prescribed`) porque o STJ ainda decide o
  tema (D6). As referências legais devem ser revisadas por um advogado antes de produção.
- **Texto do redator.** O redator é um LLM: tom e naturalidade não são garantidos por código; só
  valores e fluxo são. O juiz só observa.

## Como foi construído

Cada mudança de código nasceu de um teste que falhou (commit vermelho, depois o verde). Cada tarefa
passou por uma revisão antes de seguir, e cada etapa teve uma revisão do branch inteiro. Conversas
reais com Claude acharam defeitos que os testes não pegavam, e cada um virou um teste que falha
antes da correção:

- o redator pedindo o CPF completo;
- um laço de fechamento em acordo parcelado;
- um resumo errado quando as parcelas eram desiguais ("24x de R$ 146,61" quando eram 23 de
  R$ 146,43 e uma de R$ 146,61);
- dois acordos criados por duas abas para o mesmo devedor;
- dados pessoais aparecendo em logs.

O histórico de commits mostra esses ciclos, e o código mantém o mínimo: funções antes de classes,
dinheiro como `Money`, fases como tabela e portas como `Protocol` com fakes nos testes.

## Estrutura

```
src/collector/domain/         regras puras: dinheiro, relógio, política, motor, fases
src/collector/application/    execução das decisões (proposta, acordo, cobrança)
src/collector/agent/          intérprete, redator, respostas padrão, guardrail
src/collector/infra/          banco (SQLite), pagamento simulado, seed
src/collector/observability/  custos, logs com máscara
prompts/                      prompts versionados (NNNN_descricao.md)
policies/retail/0001.yaml     política de negócio versionada
targets.yaml                  metas operacionais e dos evals
frontend/                     chat de teste
docs/                         decisões, transcrições, modelo local
```
