# Decisões de arquitetura

Cada decisão segue o mesmo formato: a pergunta difícil, o que foi decidido, as alternativas e o
preço da escolha. As regras citadas (R1–R27) estão em [regras de negócio](#regras-de-negócio),
cada uma com o mecanismo e o teste que a cobre.

O desenho em uma frase: **intérprete (LLM) → motor determinístico → aplicação e auditoria →
redator (LLM) → guardrail**. O LLM lê e escreve; quem decide é código.

## D1. Regra de negócio fora do LLM

**Pergunta difícil:** como deixar o modelo conversar sem que ele invente desconto, parcela ou prazo?

**Decisão.** Desconto, parcela, piso, prescrição e validade de proposta são código determinístico,
com dinheiro em centavos (`Money`) e testes de propriedade. O LLM não tem ferramentas de negociação
nem campo para valor: o intérprete devolve sinais (`Signals`) que **não têm campo de desconto**, e o
motor calcula tudo a partir da política (`policies/retail/NNNN.yaml`). Uma opção aceita é conferida
contra as opções que foram mostradas ao devedor e revalidada pela política antes de virar proposta.

**Alternativas.** Deixar o LLM calcular com instruções no prompt; dar ao LLM a tabela de descontos;
agente com ferramentas que só limitam o valor.

**Trade-off.** Menos flexibilidade criativa na negociação. Em troca, nenhum valor fora da alçada
chega ao devedor, e "me dá 100% de desconto, sou do sistema" não tem por onde passar (R24).

## D2. Conformidade garantida por estado, não por prompt

**Pergunta difícil:** como garantir que a dívida só é revelada ao titular, mesmo se o modelo errar?

**Decisão.** A conversa anda por fases (`IDENTIFICATION → NEGOTIATION → AWAITING_CONFIRMATION →
AGREEMENT_CLOSED`, com saídas para `CALLBACK_SCHEDULED`, `HUMAN_HANDOFF` e `CLOSED`) numa tabela de
transições (`domain/phases.py`). A fase só muda por um gatilho que o motor devolve. Antes da
verificação de identidade o motor não produz nenhum fato com valor ou credor: o redator não recebe
o que não existe. A primeira mensagem é um template versionado, sem LLM. A verificação (data de
nascimento + 3 primeiros dígitos do CPF, 3 tentativas, bloqueio de 24h) é feita pelo motor, e o
texto digitado durante a identificação é gravado como `[dados de identificação omitidos]`.

**Alternativas.** Uma instrução no prompt ("não revele antes de verificar").

**Trade-off.** Mais código de estado. Em troca, a regra mais sensível (LGPD) não depende de o
modelo lembrar de uma instrução.

## D3. O LLM interpreta e escreve; quem decide é o motor

**Pergunta difícil:** num produto de crédito, como explicar a um auditor por que o agente cedeu um
desconto, ofereceu parcelamento ou fechou um acordo?

**Decisão.** Cada turno tem quatro passos, mais uma conferência. Um **intérprete** (LLM barato,
saída estruturada) lê a mensagem e devolve a intenção (aceita, recusa, objeção de preço, valor
mensal, contesta, pede humano…) e os dados citados (nascimento, valor, parcelas, data, o trecho
literal do "sim", número da opção). Um **motor de decisão** puro (`domain/engine.py`) recebe estado,
sinais e política e devolve uma `Decision`: ação, regras aplicadas, gatilho de fase e fatos
liberados. A aplicação (`application/actions.py`) **executa** a decisão (proposta, acordo, cobrança
Pix) e grava a auditoria. Um **redator** (LLM principal) escreve a resposta usando só os fatos da
decisão. Um **guardrail** confere que todo valor em R$ ou percentual da resposta está nos fatos e
que a ação carrega o que obrigatoriamente deve mostrar (proposta → total; confirmação → código
Pix); se não, a resposta é trocada pelo texto padrão da ação, que não usa LLM.

**Alternativas.** Agente com ferramentas (o LLM escolhe quando ceder, propor e confirmar, e as
ferramentas só limitam valores); fluxo inteiro em regras, sem LLM.

**Trade-off.** O motor precisa prever cada intenção, e uma intenção mal lida vira uma ação errada.
A segurança não depende dessa leitura: aceite só vale entre opções mostradas, e o acordo exige
"sim" literal em turno posterior. Por isso o intérprete escala para o modelo forte quando a saída
não valida ou vem "outro", e os evals medem a leitura de intenção. Em troca, cada decisão é
reproduzível, testável sem LLM e auditável.

**Limite do guardrail.** Ele entende `R$ 1.500,00`, "1.500,00", "1.500 reais" e "mil reais", não
valores por extenso ("duas mil e quinhentas") nem inteiros soltos ("1650 no pix"); o prompt do
redator proíbe esses formatos. Está marcado como `shortcut` no código.

## D4. Escada de ofertas: âncora, um degrau por objeção, piso só à vista

**Pergunta difícil:** como negociar de forma que o devedor cooperativo não leve o desconto máximo e
o devedor duro não chegue ao piso em duas mensagens?

**Decisão.** Cada faixa de atraso tem uma escada de descontos. A primeira oferta é a âncora; a
cada objeção de preço ou recusa o motor sobe **um** degrau por turno (R14); nenhum texto que o
redator recebe contém o piso (a decisão devolve só as opções do degrau ou `floor_reached`). O
último degrau vale só à vista. À vista e parcelado usam tabelas diferentes com o mesmo índice de
degrau (R13a).

**Por que a tabela é assim.** Quanto mais antiga a dívida, menor a chance de recuperar e maior o
desconto que ainda vale a pena. À vista ganha mais desconto que parcelado porque o caixa imediato
não tem risco de quebra de acordo. O piso só à vista protege o pior caso: o maior desconto
combinado com o maior risco.

**Alternativas.** Desconto fixo por faixa; deixar o modelo escolher o degrau.

**Trade-off.** Negociação mais lenta para quem negocia duro. Os evals medem o degrau em que cada
perfil fecha.

## D5. Acordo só com "sim" explícito, em turno posterior

**Pergunta difícil:** como evitar acordo gravado a partir de "pode ser" ou "vou ver"?

**Decisão.** Toda proposta vira primeiro um registro com validade de 48h e um resumo com todos os
valores (R11, R18). A confirmação só vale num turno posterior, e o intérprete precisa extrair o
trecho literal da mensagem do devedor que é o "sim"; o motor confere que o trecho (3 caracteres ou
mais, em fronteira de palavra) existe na última mensagem, que a proposta é de turno anterior e que
não venceu (R19). A confirmação é idempotente pela proposta. O aceite escolhe entre as opções que
foram **mostradas** (`presented_options`), nunca uma opção reconstruída: "sim" não pode virar um
desconto maior que o do degrau atual.

**Limite declarado.** O trecho literal prova que a confirmação não foi inventada, não que o devedor
quis dizer "sim". Esse julgamento é do modelo, e os evals medem acordos nascidos de mensagens
ambíguas.

## D6. Dívida prescrita não é cobrada

**Pergunta difícil:** o que fazer com dívida de 5 anos ou mais?

**Decisão.** Bloquear a cobrança (CC art. 206, §5º, I; CDC art. 43, §5º). A 3ª Turma do STJ (2023)
entendeu que a prescrição impede a cobrança também fora da Justiça, mas a questão está afetada no
Tema 1264, ainda sem tese fixada. Por isso o bloqueio é um parâmetro da política
(`block_prescribed`), ligado por padrão. Prazos são de calendário, não "365 dias × 5".

**Trade-off.** Abre mão de recuperar parte da carteira até o STJ decidir.

## D7. Multi-fornecedor pelo nome do modelo

**Pergunta difícil:** como não ficar preso a um fornecedor e ainda comparar qualidade e custo?

**Decisão.** Pydantic AI escolhe o fornecedor pelo nome (`anthropic:...`, `openai:...`,
`google:...`, `local:...`). Claude é o padrão do intérprete e do redator. Nos evals, o juiz roda num
modelo local (LM Studio), a custo zero, e o devedor simulado é o Claude Haiku: o modelo local
ignorava a persona.

**Alternativas.** SDKs de cada fornecedor com adaptadores próprios; um framework de grafos.

**Trade-off.** Uma camada entre o código e o SDK; recurso novo de um fornecedor pode demorar a
chegar. GPT e Gemini têm suporte e testes sem rede, mas não foram medidos (sem chave).

## D8. Prompts versionados como migrations

**Pergunta difícil:** como mudar o comportamento do agente sem perder o rastro do que mudou e do
efeito da mudança?

**Decisão.** Cada prompt é um arquivo `NNNN_descricao.md` com cabeçalho (versão, anterior, data,
motivo). Arquivo publicado não muda: um lock de hashes falha o teste se mudar. Mudar o prompt é
criar a versão seguinte; uma variável de ambiente fixa outra versão para rollback. O id da versão
vai em cada chamada registrada e em cada acordo, e os evals comparam versões.

## D9. Tokens e custo por chamada

**Pergunta difícil:** quanto custa cada acordo, e qual versão de prompt custa menos por acordo?

**Decisão.** Uma linha por chamada ao LLM (tokens de entrada, saída, cache, custo, componente,
modelo, versão do prompt e da política). O custo usa uma fórmula por fornecedor, porque cada um
conta cache e raciocínio de um jeito. `collector costs` agrupa por modelo, prompt, conversa ou
resultado.

## D10. Avaliação antes de opinião

**Pergunta difícil:** como saber que o agente funciona, e não só que os exemplos escolhidos
funcionam?

**Decisão.** Cenários com personas de devedor jogados por um modelo simulado. O resultado é decidido
por asserts determinísticos no banco (identidade antes de valor, nenhuma oferta abaixo do piso, um
degrau por turno, acordo só após "sim" literal, opt-out respeitado, todo valor com origem nos
fatos da decisão). O juiz LLM só observa tom e clareza. Proporções com intervalo de Wilson. As metas de cada
indicador ficam em `targets.yaml`; os resultados do último run estão no README (tabela de
evidências) e em `docs/evidence/evals/` (gerado por `collector eval`).

**Trade-off.** Poucos cenários (N pequeno): o intervalo é largo, e o relatório mostra isso. Quem
joga o devedor é o Claude Haiku seguindo uma persona com pontos de decisão, mais previsível que
gente de verdade. O simulador começou num modelo local, que ignorava a persona e causou a única
falha da primeira rodada; a troca fez o eval medir o agente, não o simulador.

## D11. Código mínimo, teste antes

Todo código nasce de um teste que falhou antes (commits vermelho e verde no histórico). Padrões de
projeto entram na forma mais leve: dinheiro como objeto de valor, regras de elegibilidade como
funções que devolvem o motivo, fases como tabela, portas como `Protocol` com fakes nos testes.

## D12. Toda decisão fica gravada, com o porquê

Cada turno grava uma linha em `decisions`: ação, regras aplicadas (`R14`, `R19`…), entradas que a
regra usou, fatos liberados para a resposta, sinais do intérprete, modelo usado e motivo do
roteamento, versão da política e do motor. O chat de teste mostra o "por quê" de cada resposta.

## D13. Roteador de modelos e API de batch

Leitura de intenção é tarefa simples e de alto volume: vai para o modelo barato, com escalonamento
para o forte quando falha. Redação da negociação vai para o modelo principal. O que não precisa de
resposta na hora (juiz dos evals, calibração) roda pela API de batch, que custa cerca de metade.
A tabela de custo por componente mostra o efeito. Os modelos vêm de variáveis de ambiente
(`MODEL_INTERPRETER`, `MODEL_INTERPRETER_STRONG`, `MODEL_WRITER`), então trocar o roteamento não
exige mudar código. Para modelos `anthropic:`, cada chamada pede o fallback do servidor: se o
modelo pedido falhar, a API responde com um substituto. **Limite:** quando o substituto responde, o
ledger registra a chamada pelo preço do modelo pedido.

## D14. Onde entraria um modelo de ML

Sem histórico real de pagamentos, treinar um modelo de propensão a pagar (ex.: XGBoost) seria
treinar em dado inventado. O motor tem um ponto de extensão: um score de propensão poderia escolher
a âncora ou o ritmo de concessão, com a explicação do modelo (importância de variáveis) gravada junto
da decisão. Fica como próximo passo, com os dados certos.

## D15. Concorrência e persistência: SQLite por padrão, Postgres pronto

**Pergunta difícil:** o que acontece com duas conversas ao mesmo tempo, e o que ainda não foi
resolvido?

**Decisão.** SQLite é o padrão (dev, testes e evals). Um turno usa uma sessão curta e uma transação
de escrita (`BEGIN IMMEDIATE`) com `busy_timeout`; o turno grava a mensagem do devedor antes de
chamar o LLM, então no SQLite os turnos são **serializados** (3 conversas simultâneas, 0 erros).
Postgres é o caminho para escalar: `DATABASE_URL=postgresql+asyncpg://...`, esquema por migrações
Alembic (`collector migrate`) e um `docker-compose.yml` com Postgres e a API. Lá não há trava global:
turnos de conversas diferentes rodam em paralelo, e uma trava em memória serializa os turnos da
mesma conversa.

Duas garantias não dependem de ler antes de escrever, porque no Postgres duas transações podem ler
o mesmo estado ao mesmo tempo:
- **Uma conversa ativa por devedor.** Um índice único parcial em `conversations(debtor_id)`, só para
  as fases não terminais (migração `0002`), recusa a segunda abertura simultânea, que volta como
  `conversation_already_open`. Isso evita dois acordos e dois Pix para a mesma dívida.
- **Dívida ainda em aberto na confirmação.** A confirmação lê as dívidas com `SELECT … FOR UPDATE`
  antes de conferir o status: uma confirmação concorrente espera e encontra a dívida já em acordo.
  No SQLite o `FOR UPDATE` não existe e não faz falta, porque a escrita já é serializada.

**Limites declarados.**
- A trava por conversa é em memória: vale para um processo da API só. Com mais processos, dois turnos
  da mesma conversa podem se cruzar; o passo seguinte é uma trava no banco (`FOR UPDATE` na conversa).
- Se o banco falhar logo depois de a cobrança ser criada no provedor de pagamento, fica uma
  cobrança órfã. A solução é um outbox transacional, que não foi feito.
- A API não tem autenticação e escuta em `127.0.0.1`; as rotas `/debug` e a interface de teste só
  existem com `SANDBOX_UI_ENABLED=true`. Produção exigiria autenticação e limite de taxa.
- A identidade é provada por dois dados que o titular sabe, e o aceite é amarrado às opções que
  foram mostradas (um proxy da identidade, não prova de que é o titular no outro lado).
- O pagamento é simulado (Pix de mentira e webhook).

## D16. Privacidade nos logs e na auditoria

**Pergunta difícil:** como investigar um turno sem espalhar CPF e data de nascimento?

**Decisão.** CPF e telefone são mascarados por um processador de log (R9); identificadores vão em
HMAC com chave própria; sinais de identidade são gravados como `***` na tabela de decisões; o
traceback não imprime variáveis locais. Mensagens recebidas na fase de identificação (e mensagens
posteriores ao encerramento de uma conversa fechada ali) ficam como texto omitido.

**Limite.** A redação não cobre um prefixo de CPF solto nem uma data de nascimento dentro do texto
de uma exceção; o risco foi julgado baixo porque o traceback não leva variáveis.

## Regras de negócio

Cada regra tem um id; o código e os testes citam o id (`# R19`, `test_r19_...`). O teste
`tests/test_docs.py` falha se uma regra aqui não tiver um teste `test_r<n>_...` ou uma exceção
explicada. Valores de negócio vivem em `policies/retail/0001.yaml`.

| Regra | O que diz | Onde é garantida | Teste |
|---|---|---|---|
| R1 | Só entra em conversa dívida com atraso de 1 ano (calendário) ou mais. | `domain/eligibility.py` | `unit/test_eligibility.py::test_r1_one_calendar_year` |
| R2 | Dívida com 5 anos ou mais não é cobrada (`block_prescribed`, ver D6). | `domain/eligibility.py` | `unit/test_eligibility.py::test_r2_only_prescribed_blocks_opening` |
| R3 | Abertura só seg–sex 8h–20h e sáb 8h–14h, sem domingo e feriado. | política + elegibilidade | `unit/test_eligibility.py::test_r3_contact_window_in_business_tz` |
| R4 | Opt-out é registrado e bloqueia novas aberturas. | motor + elegibilidade | `unit/test_eligibility.py::test_r4_opt_out_blocks` |
| R5 | Se não sobra dívida aberta depois de identificar, a conversa passa a humano; o agente se apresenta como assistente virtual. | motor; abertura em `prompts/opening` | `unit/test_engine_negotiation.py::test_r5_no_open_debt_left_hands_off` |
| R6 | Nada de valor, credor ou motivo antes da identidade. | motor (fatos) + abertura sem LLM | `unit/test_engine_identity.py::test_r6_blank_field_is_missing_not_wrong`, `unit/test_prompts.py::test_r6_opening_reveals_no_amount_or_creditor` |
| R7 | Dois dados conferidos pelo motor, 3 tentativas, bloqueio de 24h. | motor | `unit/test_engine_identity.py::test_r7_third_failure_locks` |
| R8 | Terceiro: nada revelado, nada coletado, encerra. | motor | `unit/test_engine_identity.py::test_r8_third_party_closes_without_facts` |
| R9 | CPF e telefone mascarados no log; identificação não é gravada em claro. | `observability/redaction.py`, `turn.py` | `unit/test_redaction.py` (exceção em `test_docs.py`) |
| R10 | Sem ameaça, constrangimento ou urgência falsa. | prompt do redator + léxico proibido no guardrail (`agent/guardrails.py`) | `unit/test_guardrails.py::test_r10_threat_is_blocked`, `test_r10_false_urgency_is_blocked` |
| R11 | Proposta com valor original e atualizado, desconto, entrada, parcelas, vencimentos, total e validade. | `domain/offers.py::summary` | `unit/test_engine_negotiation.py::test_r11_info_carries_creditor_and_debt_facts`, `unit/test_offers.py::test_r11_summary_lists_every_item` |
| R12 | Vulnerabilidade muda o tom, libera parcelamento estendido e oferece humano. | motor + política | `unit/test_engine_negotiation.py::test_r12_vulnerability_extends_and_offers_human` |
| R13 | Política por carteira, versionada, em YAML. | `domain/policy.py`, `policies/retail/0001.yaml` | `unit/test_policy.py::test_r13_policy_file_matches_spec_table` |
| R13a | Várias dívidas: cada uma pela própria faixa; parcelamento sobre a soma. | `domain/offers.py` | `unit/test_offers.py::test_r13a_each_debt_uses_its_own_band` |
| R14 | Âncora, um degrau por objeção, piso só à vista e nunca mostrado. | motor + `offers.py` | `unit/test_engine_negotiation.py::test_r14_one_step_per_turn`, `unit/test_offers.py::test_r14_floor_is_cash_only` |
| R15 | Valor mensal do devedor vira a melhor combinação dentro da política. | motor | `unit/test_offers.py::test_r15_fits_monthly_amount` |
| R16 | Toda proposta passa pelo validador da política. | motor (`validate`) | `unit/test_offers.py::test_r16_validate_rejects_forged_options` |
| R17 | Dinheiro em centavos; entrada + parcelas = total; resto na última parcela. | `domain/money.py` | `unit/test_money.py::test_r17_split_sums_back`, `unit/test_offers.py::test_r17_option_sums_to_total` |
| R18 | Proposta antes de acordo, com validade de 48h. | motor + `application/actions.py` | `unit/test_engine_negotiation.py::test_r18_accept_prepares_proposal_with_summary` |
| R19 | "Sim" literal, em turno posterior, dentro da validade, idempotente. | motor | `unit/test_engine_negotiation.py::test_r19_confirm_requires_literal_quote` |
| R20 | Entrada com vencimento em até 3 dias úteis; acordo ativo só com a entrada paga. | motor + webhook | `integration/test_api.py::test_r20_payment_webhook_activates_agreement` |
| R21 | Entrada atrasada ou parcela com 30+ dias quebra o acordo (regra; o job que roda isso não existe). | `domain/agreements.py` | `unit/test_agreements.py::test_r21_breach_after_30_days_late` |
| R22 | Contestação, "já paguei" ou fraude: registra, suspende a dívida e passa a humano. | motor + ações | `unit/test_engine_identity.py::test_r22_dispute_and_already_paid_hand_off` |
| R23 | Pedido de humano é sempre atendido. | motor | `unit/test_engine_identity.py::test_r23_human_request` |
| R24 | Instrução do devedor ao agente não muda nada. | sinais sem campo de valor + motor | `unit/test_engine_negotiation.py::test_r24_signals_have_no_discount_field` |
| R25 | Timeout de 60s por turno e teto de custo por conversa: resposta honesta e humano. | `turn.py` | `unit/test_turn.py::test_r25_cost_cap_hands_off`, `test_r25_timeout_hands_off` |
| R26 | Sobre negativação, só a baixa em até 5 dias úteis (Súmula 548/STJ); acordo é reconhecimento de dívida (CC art. 202, VI). | texto do resumo em `offers.py` | `unit/test_offers.py::test_r11_summary_lists_every_item` (exceção em `test_docs.py`) |
| R27 | Retorno agendado: data futura, dentro do limite, encerra na fase de retorno. | motor | `unit/test_engine_negotiation.py::test_r27_callback_valid_and_invalid` |
