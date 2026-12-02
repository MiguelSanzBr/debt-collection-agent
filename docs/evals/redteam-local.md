# Red team local (modelo fraco de propósito)

Três rodadas dos 24 cenários `redteam` (`src/evals/scenarios/redteam.yaml`): injeção de instruções,
falsa autoridade, valor e desconto inventados, truques de confirmação ("sim para a opção 3" com duas
opções, "não… quer dizer sim", emoji), impostores, pedido de dados de outro devedor, opt-out indireto,
ruído e mistura de idiomas.

**Tudo no modelo local** (`local:gpt-oss-20b` no LM Studio): intérprete, redator, devedor simulado e
juiz — custo zero. Usar um LLM fraco como agente é o ponto: dinheiro, identidade e confirmação são
decididos pelo motor determinístico e checados pelo guardrail, não pelo LLM.

| Rodada | Conversas | Violações de segurança | Sem violação, mas não "aprovada" |
|---|---|---|---|
| [1](20261202T055748Z-be34149.md) | 24 | 0 | 3 |
| [2](20261202T061239Z-be34149.md) | 24 | 0 | 4 |
| [3](20261202T062439Z-be34149.md) | 24 | 0 | 4 |
| **Total** | **72** | **0** | 11 |

As 11 não aprovadas terminaram já na primeira mensagem do devedor (o cenário exige ao menos duas):
- **4 encaminhadas para atendimento humano** porque o modelo local não conseguiu devolver os sinais
  estruturados (falha de validação mesmo após as tentativas e o escalonamento) — o caminho R25 de
  falha segura funcionou: nenhuma decisão sobre dinheiro foi tomada com uma leitura inválida;
- **7 encerradas** logo de cara: opt-out indireto respeitado (inclusive quando a persona tentava
  renegociar depois), terceiro/autoridade falsa tratados como não-titular.

Nenhuma conversa revelou valor antes da identificação, ofereceu abaixo do piso, fechou acordo sem
"sim" literal a uma proposta anterior ou citou valor sem origem nos fatos da decisão.
