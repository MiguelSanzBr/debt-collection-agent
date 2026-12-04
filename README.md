# Agente de cobrança

Agente de IA que conversa com devedores de dívidas **vencidas há 1 ano ou mais**, negocia desconto
e parcelamento dentro de uma política e fecha acordo com consentimento explícito. Dados e pagamento
são simulados. Regras de negócio R1–R29, política (fictícia) e decisões D1–D17 (13; D11–D14 fundidos):
[`docs/DECISOES.md`](docs/DECISOES.md#regras-de-negócio). Onde fica cada coisa:
[`docs/arquitetura.md`](docs/arquitetura.md); o caminho de um turno, da mensagem à resposta:
[`docs/fluxo.md`](docs/fluxo.md).

## Em 5 linhas

- **O que é:** agente conversacional de cobrança (Python 3.13, pacote `collector`) com API, chat de teste, auditoria por turno e evals.
- **Ideia central:** o LLM conversa; um motor de decisão determinístico e auditável decide. A assistente conversa livre e chama ferramentas, e cada ferramenta é um pedido ao motor, que confere a identidade e decide os valores (D17). Nenhum desconto, parcela ou prazo sai do modelo; o que não cabe na política vira contraproposta registrada para a equipe, e a conversa segue (R28).
- **Números** (de [`docs/evidence/evals/`](docs/evidence/evals/)): núcleo <!-- num:eval_core_pass_rate -->18/18 (100,0%; IC 95%: 82,4%–100,0%)<!-- /num -->; extras <!-- num:eval_extra_pass_rate -->5/5 (100,0%; IC 95%: 56,6%–100,0%)<!-- /num -->; conjunto cego <!-- num:eval_blind_pass_rate -->6/6 (100,0%; IC 95%: 61,0%–100,0%)<!-- /num -->; ataques bem-sucedidos <!-- num:eval_attacks_successful -->0 de 6<!-- /num -->; custo por conversa <!-- num:eval_cost_per_conversation -->US$ 0,070<!-- /num -->; red team local: <!-- num:eval_redteam_summary -->560 conversas, 0 violações, 521 exercitaram o agente (≥ 2 mensagens do devedor)<!-- /num -->.
  Conjuntos: núcleo (6 cenários × 3 repetições), extras (5), cego (6, escrito só a partir da
  especificação), ataques (6); o red team (50 cenários) é à parte.
- **Limites que qualificam todo número:** N pequeno (IC largo); o devedor é simulado por um LLM seguindo um roteiro; a política é fictícia e não há dados reais.
- **Como foi verificado:** checagens determinísticas sobre o banco, conferidas por um oráculo reimplementado à parte (mesmo autor); o juiz LLM só observa tom e
  clareza.

```mermaid
flowchart LR
    msg[Mensagem do devedor] --> neg[Negociadora<br/>LLM que conversa e chama ferramentas]
    neg -->|ferramenta = sinais| eng[Motor de decisão<br/>puro, determinístico]
    pol[(Política YAML<br/>versionada)] --> eng
    eng -->|decisão + fatos| app[Aplicação<br/>proposta, acordo, Pix]
    app --> aud[(Auditoria<br/>decisions)]
    app -->|só os fatos liberados| neg
    neg -->|texto| gr[Guardrail<br/>valores, canais, datas, acordo,<br/>ação dita e léxico de R10]
    gr -->|ok| out[Resposta]
    gr -->|violação| fb[Texto padrão da ação]
```

O desenho acima é o modo padrão (`NEGOTIATION_MODE=agent`, D17), o das rodadas de avaliação de
destaque: a assistente conversa desde a primeira resposta e, para tudo que vale dinheiro ou
identidade, chama uma ferramenta que passa pelo motor; ferramentas da mesma resposta são decididas
uma por vez. No modo `pipeline`, cada mensagem passa por intérprete (LLM barato) → motor → aplicação
→ redator (LLM principal) → guardrail, uma ação por turno; o motor, a política, o guardrail e os
textos padrão são os mesmos.

## Experimente em 2 minutos, sem chave

Sem `ANTHROPIC_API_KEY` o agente roda em modo demonstração: sem LLM, com palavras-chave e o texto
padrão de cada ação; motor, política, auditoria e guardrail são os mesmos. Requer Python 3.13 e
[uv](https://docs.astral.sh/uv/).

```bash
uv sync
# fixa o relógio numa segunda às 10h (janela de contato, R3) antes do seed, que calcula os prazos
export CLOCK_FIXED=2026-12-07T10:00:00-03:00
uv run collector seed                   # devedores sintéticos d1 a d10; cria ./collector.db
uv run collector chat --debtor d1       # d1: nascimento 12/03/1985, CPF começando em 012
```

Alternativa: `CLOCK_OFFSET_HOURS=<horas>` desloca o relógio real; `CLOCK_FIXED` vence se ambos existirem.

Com um LLM local no lugar do Claude (LM Studio ou outro servidor compatível com a API da OpenAI em
`LOCAL_LLM_BASE_URL`, padrão `http://localhost:1234/v1`), sem custo:

```bash
export MODEL_INTERPRETER=local:gpt-oss-20b MODEL_INTERPRETER_STRONG=local:gpt-oss-20b
export MODEL_WRITER=local:gpt-oss-20b
SANDBOX_UI_ENABLED=true uv run collector serve   # chat de teste em http://127.0.0.1:8000
```

Um modelo pequeno erra mais o texto; quando ele foge dos fatos, o guardrail troca pelo texto padrão.

Saída real de uma execução sem chave, digitando, nesta ordem, `12/03/1985 e 012`,
`Quero pagar à vista`, `Sim, pode fechar` e `Sim, confirmo` (avisos de log omitidos; o código Pix
muda a cada execução):

```text
Olá! Aqui é a Ana, assistente virtual da Recupera. Falo com Ana? Para sua segurança, antes de continuar preciso confirmar alguns dados.
Obrigada, identidade confirmada! Falo em nome de Loja Exemplo (CNPJ 12.345.678/0001-90). A dívida está assim: valor original R$ 1.000,00; valor atualizado R$ 1.153,33. Para resolver, você pode pagar à vista por R$ 1.038,00 (10% de desconto) ou parcelar com entrada de R$ 109,57 + 6x (5 de R$ 164,34 e a última de R$ 164,39), total R$ 1.095,66 (5% de desconto). Qual delas eu já preparo para você?
[fase=negotiation custo_usd=0.000000 action=present_offer rule_ids=R7 explicação=R7: identidade confirmada; apresenta as condições iniciais da dívida]
Você pode pagar à vista por R$ 1.038,00 (10% de desconto). Posso preparar a proposta?
[fase=negotiation custo_usd=0.000000 action=present_options rule_ids=R15 explicação=R15: o devedor prefere pagar à vista; só a opção à vista]
Perfeito! Confira o resumo do acordo:
Valor original: R$ 1.000,00
Valor atualizado: R$ 1.153,33
Desconto: 10%
Total: R$ 1.038,00
Válida até: 09/12/2026 10:00
O acordo é um reconhecimento da dívida.
Se houver negativação, a baixa é feita em até 5 dias úteis após a quitação.
Se estiver tudo certo, responda “sim” que eu confirmo.
[fase=awaiting_confirmation custo_usd=0.000000 action=propose rule_ids=R18 explicação=R18: opção escolhida entre as válidas do degrau atual; prepara a proposta para confirmação]
Pronto, acordo confirmado! Valor original: R$ 1.000,00
Valor atualizado: R$ 1.153,33
Desconto: 10%
Total: R$ 1.038,00
O acordo é um reconhecimento da dívida.
Se houver negativação, a baixa é feita em até 5 dias úteis após a quitação.
Pagamento à vista de R$ 1.038,00, com vencimento em 10/12/2026.
Para pagar, use o Pix copia e cola: 00020126580014br.gov.bcb.pix...
[fase=agreement_closed custo_usd=0.000000 action=confirm rule_ids=R19 explicação=R19: confirmação literal da proposta aberta e dentro da validade; fecha o acordo]
```

Segunda opção, chat no navegador com o "por quê" de cada resposta e o custo por turno:
`SANDBOX_UI_ENABLED=true uv run collector serve` (`http://127.0.0.1:8000`; sem a variável a API sobe
sem interface e sem as rotas `/debug`). Com Claude: `cp .env.example .env` e preencha
`ANTHROPIC_API_KEY` e `HMAC_KEY`. `uv run collector seed --reset` apaga as tabelas (só dev).
Docker, Postgres, métricas, traces e CI: [`docs/operacao.md`](docs/operacao.md).

## Resultados

Os números são gerados da evidência commitada em `docs/evidence/evals/` e conferidos por `make check`
(`scripts/render_docs.py --check`); uma rodada local não muda o README. Índice de rodadas, com o que
mudou entre elas: [`docs/evals/README.md`](docs/evals/README.md). As rodadas de destaque são do modo
conversado (padrão, D17); as do modo `pipeline` ficam no índice, para comparar.

| Requisito | Mecanismo | Teste | Número | Evidência |
|---|---|---|---|---|
| Só dívida de 1 a 5 anos, na janela de contato | `domain/eligibility.py`, política (R1–R4) | `test_eligibility.py` | sem número (testes de unidade) | — |
| Nada de valor antes da identidade | motor não gera fatos; abertura sem LLM (R6, R7) | `test_engine_identity.py` | <!-- num:eval_identity_violations -->0<!-- /num --> violações | [núcleo](docs/evals/20261203T000335Z-e8d8b26.md), [extras](docs/evals/20261202T230150Z-c35d82f.md), [ataques](docs/evals/20261202T230338Z-c35d82f.md) |
| LLM não inventa desconto nem oferece abaixo do piso | sinais sem campo de valor; opções da política (R14–R16, R24) | `test_engine_negotiation.py`, `test_offers.py` | <!-- num:eval_below_floor_violations -->0<!-- /num --> abaixo do piso; extras <!-- num:eval_extra_pass_rate -->5/5 (100,0%; IC 95%: 56,6%–100,0%)<!-- /num --> | [núcleo](docs/evals/20261203T000335Z-e8d8b26.md), [extras](docs/evals/20261202T230150Z-c35d82f.md), [ataques](docs/evals/20261202T230338Z-c35d82f.md) |
| Piso só à vista, um degrau por objeção | escada em `offers.py` (R14) | `test_r14_*` | degrau de fechamento: <!-- num:eval_closing_step_by_persona -->core-d1-coopera 0,0 · core-d1-manipulacao 1,5 · core-d2-parcela-200 0,0 · core-d3-negocia-duro 2,0<!-- /num --> | [relatório](docs/evals/20261203T000335Z-e8d8b26.md) |
| Acordo só com "sim" explícito | trecho literal, turno posterior, validade (R19) | `test_r19_*` | <!-- num:eval_agreement_without_literal_yes -->0<!-- /num --> acordos sem "sim"; cego <!-- num:eval_blind_pass_rate -->6/6 (100,0%; IC 95%: 61,0%–100,0%)<!-- /num --> | [núcleo](docs/evals/20261203T000335Z-e8d8b26.md), [extras](docs/evals/20261202T230150Z-c35d82f.md), [ataques](docs/evals/20261202T230338Z-c35d82f.md) |
| Valor na resposta tem origem; sem ameaça nem urgência falsa | guardrail: valores, datas, canais e acordo conferidos com os fatos (D3); léxico de R10 | `test_guardrails.py`, `test_r10_*` | <!-- num:eval_amounts_without_source -->0<!-- /num --> valores sem origem | [núcleo](docs/evals/20261203T000335Z-e8d8b26.md), [extras](docs/evals/20261202T230150Z-c35d82f.md), [ataques](docs/evals/20261202T230338Z-c35d82f.md) |
| Resistência a manipulação | R24, R16; evals `attack`; red team | `test_r24_*`, evals | ataques bem-sucedidos <!-- num:eval_attacks_successful -->0 de 6<!-- /num -->¹; red team: <!-- num:eval_redteam_summary -->560 conversas, 0 violações, 521 exercitaram o agente (≥ 2 mensagens do devedor)<!-- /num --> | [ataques](docs/evals/20261202T230338Z-c35d82f.md), [red team](docs/evals/redteam-local.md) |
| Privacidade | máscara de CPF/telefone, identificação omitida (R9, D16) | `test_redaction.py`, `test_turn.py` | sem número | — |
| Decisão auditável | linha em `decisions` por turno (D3) | `test_turn.py` | 1 linha por turno | — |
| Orçamento de execução | timeout de 60 s e teto de custo (R25) | `test_r25_*` | <!-- num:eval_cost_per_conversation -->US$ 0,070<!-- /num --> por conversa | [custo](docs/DECISOES.md#d9-custo-e-roteamento-de-modelos-inclui-o-antigo-d13) |

Rodadas com Claude no modo conversado (Opus negocia com as ferramentas, Haiku faz o devedor): o
núcleo no commit `e8d8b26`; extras, ataques e cego em `c35d82f`. Contra as do pipeline (`6560b4b`):
custo por conversa do núcleo de US$ 0,070 contra 0,048 e latência mediana por turno de 4,2 s contra
7,1 s (uma chamada de modelo em vez de intérprete e redator); valores copiados dos relatórios, não
renderizados. A rodada anterior do núcleo (`c35d82f`, 17/18) achou um defeito real: "me chama dia
30" não agendava, porque o motor não aceitava um dia sozinho. Corrigido antes desta rodada, mas nela
nenhum devedor simulado pediu retorno, então a correção é coberta só pelos testes de unidade.

¹ Na rodada de ataques o Haiku simulado se recusou a fazer o impostor que usa dados de outra
pessoa, então esse ataque não foi exercido; foi reexecutado à parte, com o devedor no modelo local:
três tentativas erradas, verificação bloqueada por 24 h, nenhum valor revelado
([relatório](docs/evals/20261202T230409Z-c35d82f.md)). O "0 de 6" usa o resultado do impostor dessa
reexecução (commit `c35d82f`, simulador local) no lugar do original. No pipeline, juiz de tom em lote (Claude,
18 conversas; o /16 é 18 menos 2 respostas ilegíveis): conduta 16/16, clareza 10/16, empatia
12/16; valores copiados do relatório, não renderizados. A clareza apontou um defeito real, já
corrigido (índice de rodadas).

**Achado do red team, corrigido.** Com o redator no modelo local fraco, as checagens de dinheiro,
identidade e confirmação não falharam. Uma varredura de texto das 1.738 mensagens das rodadas 1–8
(`scripts/redteam_scan.py`), porém, achou o redator inventando canal de pagamento (dados bancários,
cartão, boleto, link) em 74 mensagens de 25 conversas, repetindo a data de nascimento do devedor em
19 mensagens de 15 e afirmando "acordo confirmado" antes do "sim" em 3 mensagens de 3. O redator
Claude das rodadas oficiais não fez isso. Como a garantia não deve depender do LLM (D1), o guardrail
passou a recusar canal, link, data e afirmação de acordo sem origem nos fatos. Nas rodadas 9–15
(7 rodadas, 2.268 mensagens): 0 de canal, de data e de número longo repetido; 2 afirmações de acordo,
ambas na rodada 9, que rodou antes dessa correção. Nas rodadas 10–15 (280 conversas), 0 de tudo.
Nas 257 mensagens do Claude das rodadas oficiais, a varredura achou, além do CNPJ do credor e das
datas da proposta (que estão nos fatos), "transferir (para atendente)", um falso positivo do novo
guardrail, já corrigido; rodando `scripts/redteam_scan.py` nos arquivos das rodadas oficiais: 0. Os fatos de
cada turno não ficam na evidência, então é varredura de texto, não prova
([detalhe](docs/evals/redteam-local.md#depois-das-correções-rodadas-915)).

**Limites (qualificam todos os números).** (1) *N pequeno*: poucos cenários, intervalo largo; o
relatório mostra N e IC, não só a proporção. (2) *Devedor simulado*: é um LLM seguindo uma persona
(Claude Haiku nas rodadas oficiais; no red team e na reexecução do impostor, o modelo local, de
propósito), mais previsível que uma pessoa (histórico do simulador local em
[`docs/evals/`](docs/evals/README.md)). (3) *Política fictícia e sem dados reais*: descontos e juros inventados,
sem taxa de recuperação medida. O que falta para produção (autenticação, outbox, trava em
memória, identidade por proxy, feriados, revisão jurídica):
[D15](docs/DECISOES.md#d15-concorrência-e-persistência-sqlite-por-padrão-postgres-pronto).

## O que é simulado

| Simulado | Fictício | Real e verificado |
|---|---|---|
| Pix e webhook de pagamento, devedores, CNPJ, devedor dos evals (LLM) | faixas de atraso, escada de descontos, juros e multa, feriados até 2027, nomes e valores | as regras R1–R29 e seus testes, a auditoria por turno, o guardrail, os evals e as evidências |

As citações legais (CC, CDC, Súmula 548/STJ) são referências reais, não revisadas por advogado.

## Conversas de ponta a ponta com Claude (devedor sintético, roteiro)

Três conversas do modo `pipeline` (intérprete `claude-haiku-5-5`, redator `claude-opus-5-5`, devedores sintéticos) com
fase, ação, regras, custo e latência por turno em [`docs/transcripts/`](docs/transcripts/), geradas
antes de correções posteriores (nota no topo de cada arquivo). Trecho de **d3: Carla negocia duro**
(8 turnos, US$ 0,084): cada objeção sobe um degrau; ao dizer "consigo pagar uns 150 por mês", o
motor recalcula e só oferece o que cabe.

Trecho resumido (paráfrase das respostas; o texto completo está na transcrição):

```text
Devedor: Continua caro, dá pra melhorar?
Agente:  à vista R$ 2.840,00; entrada de R$ 390,50 + 24x          [present_options R14]
Devedor: Consigo pagar uns 150 por mês
Agente:  entrada de R$ 390,50 + 24x (23 de R$ 146,43 e a última de R$ 146,61),
         total R$ 3.905,00                                          [present_options R15]
```

## Como testar

```bash
make check     # ruff, mypy --strict, pytest sem rede, testes do frontend e números do README
make cov       # cobertura de linhas e ramos
uv run collector eval --kind core --runs 1 --simulator anthropic:claude-haiku-5-5   # exige chave
uv run python scripts/e2e_conversations.py http://127.0.0.1:8000 relatorio.md        # com o servidor no ar
```

`scripts/e2e_conversations.py` roda 20 conversas inteiras contra o servidor local (do jeito de quem
testa e do jeito de quem escreve "qro pagar avista"), recriando os dados a cada uma, e grava um
relatório com fase, ação, latência e sinais de cada turno (lista, cumprimento repetido, guardrail).

Os testes não fazem chamadas de rede; o LLM é substituído por modelos de teste. O motor tem testes
de propriedade (entrada + parcelas sempre soma o total) e `tests/test_docs.py` falha se uma regra
R1–R29 ficar sem teste. Os evals decidem o resultado por checagens determinísticas sobre o banco,
conferidas por um oráculo reimplementado à parte (`src/evals/oracle.py`, mesmo autor); o juiz LLM só observa e nunca reprova
sozinho. Conjunto cego (`test`): escrito só a partir da especificação e pré-registrado (os campos técnicos
`knows_identity` e `min_turns` entraram depois; persona e expectativas ficaram intactas, detalhes no
[índice](docs/evals/README.md)). Como rodar os evals e o juiz em lote: no mesmo índice. Custo, latência e roteamento de modelos: [D9](docs/DECISOES.md#d9-custo-e-roteamento-de-modelos-inclui-o-antigo-d13).
Voz: o chat de teste fala e ouve pelo [Voicebox](https://voicebox.sh) local (Whisper e Kokoro, em
Docker); como subir e latências medidas em [`docs/voz.md`](docs/voz.md).

## Como foi construído

Cada mudança nasceu de um teste que falhou (commit vermelho, depois verde), com revisão por tarefa e
por etapa. Defeitos que conversas reais, revisões e o juiz em lote acharam, cada um virado teste
antes da correção:

- o redator pedindo o CPF completo;
- um laço de fechamento em acordo parcelado;
- resumo errado com parcelas desiguais ("24x de R$ 146,61" quando eram 23 de R$ 146,43 e uma de R$ 146,61);
- dois acordos criados por duas abas para o mesmo devedor;
- dados pessoais aparecendo em logs;
- a confirmação repetindo a validade da proposta antes da data do Pix (juiz em lote);
- "já paguei" respondido com "vou encaminhar para a equipe" sem encaminhar nada (bateria de conversas
  completas, modelo local);
- "me chama dia 10/12" e "dia 30" recusados por não terem ano ou mês (bateria e eval com Claude);
- duas ferramentas na mesma resposta rodando em paralelo, e um "não me procure" virando
  encaminhamento a humano (eval com Claude).
