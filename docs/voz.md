# Voz

O canal de voz usa o mesmo `TurnService`; só muda a borda. Código em `src/collector/voice/`.

- `speech.py`: `to_speech` reescreve o texto do agente para o TTS (valores, parcelas, percentuais,
  datas e "Opção N" por extenso; linha de Pix nunca é lida, vira "o código Pix foi enviado por
  mensagem").
- `session.py`: `VoiceSession` abre a conversa na primeira fala (a saudação sai antes da primeira
  resposta), chama `TurnService.handle` e devolve o texto falável. STT e TTS entram como funções, então testa com fakes.
- `pipecat_app.py`: liga STT, `VoiceSession` e TTS num pipeline Pipecat. Fora do
  `pyproject.toml` e do `uv.lock`: instalar com `uv pip install pipecat-ai` (não travado, porque
  mudaria o lock do núcleo). `make check` e os testes não precisam dele.

## Serviços esperados

Não há chaves de STT/TTS no projeto. O módulo recebe os serviços prontos: STT local
(`WhisperSTTService`, sem chave) ou em nuvem (Deepgram), TTS local (`PiperTTSService`) ou em nuvem
(Cartesia, OpenAI). O transporte (telefonia SIP, WebRTC) também é escolhido por quem sobe o
processo, que roda separado da API.

## O que muda em voz

Consistente com a seção "O que muda em voz" do README.

- **Orçamento de latência.** Silêncio acima de 1 a 2 s por turno soa como queda. Meta: STT final
  menos de 0,5 s, redator até 1 s, TTS com primeiro áudio em menos de 0,5 s. A latência real não foi
  medida (sem chaves de STT/TTS); medir por turno com os serviços reais antes de afirmar.
- **Modelo menor e mais rápido** para o redator; o intérprete roda em paralelo à transcrição parcial.
- **Streaming.** Resposta falada por frase; o guardrail passaria a conferir por frase antes de falar.
  Hoje `VoiceSession` fala a resposta inteira, depois do guardrail.
- **Números falados.** Feito em `to_speech` depois do guardrail, que ainda confere o texto escrito.
  Limite: concordância feminina só na última palavra ("vinte e uma vezes").
- **CPF ditado dígito a dígito.** O motor pede só 3 dígitos e a data de nascimento, com confirmação
  por repetição, sem ler o dado de volta a quem pode não ser o titular.
- **Resumo R11 mais curto.** Falar total, parcela e validade; o resumo completo vai por SMS ou
  e-mail.
- **Confirmação gravada.** O "sim" literal (R19) vem da transcrição; a gravação do áudio é a
  evidência do consentimento, com aviso de gravação no início da ligação.
