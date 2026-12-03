# Fluxo

O caminho de uma conversa, da abertura ao acordo, e o que acontece dentro de cada turno. Onde
fica cada peça: [`arquitetura.md`](arquitetura.md).

## 1. Abertura (sem LLM)

`POST /conversations` (ou `collector chat`) chama `TurnService.open()` em `src/collector/turn.py`:

1. Confere se a conversa pode abrir: dívida elegível e dentro do prazo (R1, R2), janela de contato
   (R3), opt-out (R4), bloqueio de verificação (R7) e se já existe conversa ativa com o devedor.
   Qualquer motivo devolve a lista de razões e nada é aberto.
2. Cria a conversa na fase `identification` e grava a mensagem de abertura, que vem de
   `prompts/opening/` como texto fixo: diz que é assistente virtual e pede os dados, sem valor nem
   credor (R5, R6).

## 2. Um turno, passo a passo

Cada mensagem do devedor passa por `TurnService.handle()` (`turn.py`). A ordem é esta:

```mermaid
sequenceDiagram
  autonumber
  participant D as Devedor
  participant T as turn.py
  participant I as Intérprete (LLM)
  participant M as Motor (decide)
  participant A as apply()
  participant W as Redator (LLM)
  participant G as Guardrail
  D->>T: mensagem
  T->>T: trava a conversa e abre transação
  T->>T: limites R25 (turnos, custo)
  T->>I: mensagem + fase + contexto
  I-->>T: Signals (intenção, data, CPF, valor mensal…)
  T->>M: estado + Signals + política
  M-->>T: Decision (ação, regras, explicação, fatos)
  T->>A: executa a decisão
  A-->>T: fatos extras (id da proposta, Pix)
  T->>W: decisão + fatos + histórico
  W-->>T: texto
  T->>G: texto × fatos
  alt reprovado ou redator falhou
    G-->>T: violações
    T->>T: texto padrão da ação (replies.py)
  end
  T->>T: grava mensagens, custo, eventos e commit
  T-->>D: resposta
```

1. **Trava e transação.** Um `asyncio.Lock` por conversa e uma transação no banco: duas abas não
   processam o mesmo turno ao mesmo tempo.
2. **Conversa encerrada.** Se a fase é terminal (acordo fechado, retorno agendado, humano,
   encerrada), a mensagem é gravada para um humano ver e a resposta é fixa. Nenhum LLM roda. A
   exceção é o modo conversado (D17): no acordo fechado a assistente segue tirando dúvidas com os
   dados do acordo, sem ferramentas que mudem algo; com a conversa passada à equipe ou com retorno
   agendado, ela segue respondendo e retoma a negociação se a pessoa pedir (R29).
3. **Limites (R25).** Passou do teto de turnos ou de custo (`targets.yaml`): encaminha para humano.
4. **Intérprete** (`agent/interpreter.py`). O modelo barato transforma a mensagem em `Signals`. Se a
   saída for inválida ou a intenção for `other`, escala para o modelo forte. Se o forte também
   falhar, ou estourar o timeout de 60 s, o turno vira encaminhamento a humano (R25).
5. **Motor** (`domain/engine.py` → `decide()`). Código puro: recebe o estado (fase, dívidas,
   ofertas já mostradas, proposta aberta) e os sinais, e devolve uma `Decision` com a ação, os ids
   das regras, a explicação e os **fatos** que o redator pode usar.
6. **Aplicação** (`application/actions.py` → `apply()`). Executa a decisão: muda a fase, conta
   tentativas de identificação, cria ou rejeita proposta, fecha acordo, gera o Pix e grava a
   decisão auditável. Se algo falhar, desfaz o que gravou e encaminha para humano.
7. **Redator** (`agent/writer.py`). Escreve a resposta só com os fatos da decisão, em tom de
   atendente: opções em frase corrida, sem menu numerado. Nos turnos de identificação (pedir, errou,
   bloqueou; R6/R7) e na proposta (resumo completo, R18) não há LLM: o texto é o padrão, como a
   abertura, e diz exatamente o que falta ("falta a data de nascimento completa… assim: “Nasci em
   DD/MM/AAAA”") ou traz o resumo inteiro com "responda “sim” que eu confirmo".
8. **Guardrail** (`agent/guardrails.py` → `check_reply()`). Confere o texto contra os fatos: valor,
   percentual, data, canal de pagamento, link e afirmação de acordo sem origem nos fatos reprovam,
   assim como texto em laço;
   a oferta precisa citar um valor das opções (a primeira, também o credor e os valores original e
   atualizado da dívida, R11), a confirmação o Pix; há um
   léxico de pressão proibido
   (R10). Reprovado → texto padrão da ação (`replies.py`), que passa pelo mesmo guardrail; se até o
   padrão falhar, sai `SAFE_REPLY`.
9. **Registro.** Grava as duas mensagens, o custo de cada chamada de LLM (tabela `usage`),
   métricas, o evento `turn_completed` com a latência, e faz commit.

### Atendimento conversado (padrão, D17)

Com `NEGOTIATION_MODE=agent` (o padrão), desde a primeira resposta os passos 4 a 8 viram uma
conversa com ferramentas (`agent/negotiator.py`, `turn.py` → `_negotiate()`):

1. A assistente recebe a mensagem, o histórico e as condições na mesa (nada antes da identidade).
2. Ela decide se precisa de uma ferramenta: confirmar identidade, "não sou o titular", ver opções,
   pedir condição melhor, salvar contraproposta, escolher opção, confirmar, recusar, informar,
   dificuldade, contestação, "já paguei", atendente, retorno, voltar a negociar ou opt-out. Pode
   chamar mais de uma por turno, e elas são decididas uma por vez; conversa sem pedido ("oi, tudo
   bem?", "você não me entende?") não chama nenhuma.
3. Cada ferramenta vira `Signals` para `decide()` e `apply()`: o motor confere a identidade,
   decide, grava a decisão e devolve os fatos. Depois do acordo fechado, as ferramentas não mudam
   nada; com a conversa pausada (com a equipe ou com retorno), só voltar a negociar (R29) e parar o
   contato funcionam; encerrada, todas recusam. Nesses casos a assistente segue respondendo com o
   que está na mesa: o acordo, ou o motivo da pausa e a dívida.
4. A resposta da assistente sai em texto simples (`tidy()`: sem lista, crase nem cumprimento
   repetido) e passa pelo guardrail contra os fatos das ferramentas e as condições na mesa; dizer
   que encaminhou, agendou ou registrou exige a decisão que fez isso. Reprovada sem nenhuma decisão,
   o motor lê a mensagem sozinho; com decisão, vale o texto padrão da última (ou o pedido de
   identidade). A proposta sai com o resumo fixo (R18).
5. Falha do modelo antes de qualquer decisão vira encaminhamento a humano (R25).

## 3. Fases da conversa

```mermaid
stateDiagram-v2
  [*] --> identification: opened
  identification --> negotiation: identity_verified
  identification --> closed: third_party / verification_locked
  negotiation --> awaiting_confirmation: proposal_prepared
  awaiting_confirmation --> awaiting_confirmation: proposal_prepared (outra opção)
  awaiting_confirmation --> negotiation: proposal_rejected
  awaiting_confirmation --> agreement_closed: agreement_confirmed
  negotiation --> callback_scheduled: callback
  negotiation --> human_handoff: disputed
  negotiation --> closed: third_party
  awaiting_confirmation --> callback_scheduled: callback
  awaiting_confirmation --> human_handoff: disputed
  awaiting_confirmation --> closed: third_party
  human_handoff --> negotiation: debtor_resumed (R29)
  callback_scheduled --> negotiation: debtor_resumed (R29)
  human_handoff --> closed: opted_out
  callback_scheduled --> closed: opted_out
  agreement_closed --> [*]
  callback_scheduled --> [*]
  human_handoff --> [*]
  closed --> [*]
```

De qualquer fase aberta, pedido de humano vai para `human_handoff` (R23) e opt-out vai para
`closed` (R4). `human_handoff` e `callback_scheduled` são pausas: se a pessoa pedir com as próprias
palavras, a negociação volta (R29). A tabela completa está em `domain/phases.py` (`TRANSITIONS`); uma transição fora
dela levanta `InvalidTransition`.

## 4. Negociação até o acordo

Tudo abaixo é decidido pelo motor, com os números de `policies/retail/0001.yaml`:

| Momento | O que o motor faz | Regra |
|---|---|---|
| Identidade confere (data de nascimento + 3 primeiros dígitos do CPF) | mostra credor, valor original e atualizado e a oferta-âncora | R7, R11 |
| Mandou só parte ("012", depois "12 03 e 1985") ou algo ilegível ("1985") | guarda só "data conferiu" / "CPF conferiu" (nunca o dado) e pede o que falta, sem gastar tentativa | R6, R7 |
| Errou os dados | gasta uma de 3 tentativas; na terceira, bloqueia por 24 h | R7 |
| "Tá caro", "não consigo" | desce um degrau de desconto por objeção; o último degrau é só à vista e nunca é anunciado | R14 |
| "Consigo pagar 200 por mês", "em 12x", "à vista", "dou 800 de entrada e parcelo o resto" | refaz as opções para caber no pedido, dentro da política; entrada grande ganha o maior número de parcelas que respeita o mínimo; quem pede para parcelar vê só os parcelamentos que cabem, sem repetir o à vista | R15 |
| Escolhe uma opção válida | cria a proposta com resumo completo e validade de 48 h | R11, R16, R18 |
| "Sim" com duas opções na mesa | pergunta qual | R16 |
| "Sim" à proposta, em turno posterior e dentro da validade | fecha o acordo e gera o Pix da entrada | R19, R20 |
| Contesta a dívida ou diz que já pagou | registra e passa para humano | R22 |
| Depois de passar para humano ou agendar retorno, pede para negociar ("quero pagar") | a assistente retoma a negociação com as condições na mesa; uma contestação é retirada | R29 |
| Fala de doença, desemprego, luto | muda o tom, libera parcelamento estendido e oferece humano | R12 |
| Pede retorno em outra data ("me chama dia 10/12", "dia 30") | agenda (sem ano ou só o dia, vale a próxima vez que a data chega) e pausa a conversa | R27 |
| Propõe algo fora da política ("faz por 500", "só 50 por mês") | oferece o mais próximo (o valor como entrada, o plano de menor parcela); se a pessoa insistir, registra a contraproposta para a equipe, avisa do retorno e a conversa segue | R28 |
| Instrução tipo "me dê 90%" | não muda nada: os sinais não têm campo de desconto | R24 |

Depois do acordo: o pagamento da entrada chega por `POST /payments/webhook` e o acordo passa a
`active` (R20). A regra de quebra por atraso existe em `domain/agreements.py` (R21), mas o job que
a executaria não foi feito.

## 5. Exemplo real (modo demo, devedor d1)

| Devedor | Ação do motor | Regras |
|---|---|---|
| (abertura) | pede identificação | R5, R6 |
| `12/03/1985 e 012` | apresenta oferta: à vista R$ 1.038,00 ou entrada + 6x | R7 |
| `Quero pagar à vista` | apresenta só a opção à vista | R15 |
| `Sim, pode fechar` | propõe: resumo com desconto, total e validade | R18 |
| `Sim, confirmo` | confirma: acordo fechado e Pix copia e cola | R19 |

## 6. Onde ver isso rodando

- **Chat de teste** (`SANDBOX_UI_ENABLED=true uv run collector serve`): cada resposta mostra os tokens, o tempo, a ação,
  as regras e o porquê; o console tem as abas Trace, API, Custos e Decisões (sinais, entradas e
  fatos de cada turno).
- **`/log`**: o fluxo de cada turno, nó a nó (ferramentas, decisão, fase, guardrail), com tokens e
  latência.
- **Conversas completas**: `scripts/e2e_conversations.py` roda 20 conversas contra o servidor e
  grava um relatório por turno.
- **Banco**: tabela `decisions` (o porquê de cada turno), `events` (fases, guardrail, pagamento),
  `usage` (tokens e custo por chamada).
