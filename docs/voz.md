# Voz

O canal de voz usa o mesmo `TurnService`; só muda a borda. Código em `src/collector/voice/`.

- `speech.py`: `to_speech` reescreve o texto do agente para o TTS (valores, parcelas, percentuais,
  datas e "Opção N" por extenso, no feminino quando contam parcelas, prestações, tentativas, horas
  ou vezes: "duzentas e uma vezes", "duas parcelas"; linha de Pix nunca é lida, vira "o código Pix
  foi enviado por mensagem"; o CNPJ do credor sai da fala, que fica só com o nome).
- `session.py`: `VoiceSession` abre a conversa na primeira fala (a saudação sai antes da primeira
  resposta), chama `TurnService.handle` e devolve o texto falável. STT e TTS entram como funções, então testa com fakes.
- `voicebox.py`: STT e TTS pelo [Voicebox](https://voicebox.sh) local (Whisper e Kokoro), pelas
  rotas compatíveis com a API de áudio da OpenAI, com o SDK `openai` que já vem no projeto. Voicebox
  fora do ar vira `VoiceUnavailable` (503 na API); erro dele (modelo não baixado, voz inexistente)
  vira `VoiceFailed` com a mensagem dele (502).
- API: `POST /voice/transcribe` (corpo cru `audio/webm`, `ogg`, `mp4`, `wav` ou `mpeg`, até 10 MB →
  `{"text", "latency_ms"}`; transcrição vazia → 422) e `POST /voice/speak` (`{"text"}` → WAV, já passado por
  `to_speech`, cabeçalho `X-Latency-Ms`). Latência de cada etapa em
  `collector_voice_latency_seconds{stage="stt"|"tts"}`.
- Chat de teste (só com `SANDBOX_UI_ENABLED=true`, como as rotas acima): abas "Texto" e "Voz" no
  cabeçalho, dois módulos sobre a mesma conversa. Texto: campo de mensagem, sem áudio. Voz: o campo
  e os atalhos somem; no lugar, um microfone e uma linha de status (ouvindo, transcrevendo, agente
  pensando, agente falando), e toda resposta é falada (a saudação inclusive). Segurar o microfone
  grava e soltar envia; um toque curto começa a gravar e a fala vai sozinha quando o devedor para
  de falar (ou no próximo toque). A fala é
  transcrita e vai como mensagem do devedor pelo mesmo `POST /conversations/{id}/messages`. Começar a falar interrompe a resposta que está
  tocando; voltar para Texto para a fala e descarta a gravação.
- O navegador decodifica a gravação e manda WAV 16 kHz mono: o Voicebox lê áudio com libsndfile,
  que não abre o WebM do Chrome. Gravação sem fala (nenhuma janela de 50 ms acima de RMS 0,02)
  não vai ao Whisper, que em silêncio inventa frase ("E aí"). Limiar não calibrado com microfone
  real.
- Fim de fala (`vadStep`): os primeiros 300 ms da gravação medem o ruído da sala; fala é o que
  passa de 3× esse ruído (no mínimo 0,02); 800 ms abaixo disso depois de alguma fala encerram o
  turno. Sem fala detectada não encerra, e segurando o botão também não: quem segura decide.
  Testado com fala sintética no navegador (envio 0,8 s depois do fim da fala), não com
  microfone real em sala barulhenta.
- A resposta é falada frase a frase: a próxima frase é gerada enquanto a atual toca, com 350 ms de
  respiro entre elas (o Kokoro corta o silêncio das bordas e as frases emendavam). Cada bolha
  mostra a latência do STT ou do primeiro som do TTS.
- `pipecat_app.py`: liga STT, `VoiceSession` e TTS num pipeline Pipecat. Fora do
  `pyproject.toml` e do `uv.lock`: instalar com `uv pip install pipecat-ai` (não travado, porque
  mudaria o lock do núcleo). `make check` e os testes não precisam dele.

## Falar com o agente pelo navegador

```bash
docker compose --profile voz up -d voicebox   # 1ª vez: build do código-fonte do Voicebox 0.7.1
curl -X POST localhost:17493/models/download -H 'Content-Type: application/json' \
  -d '{"model_name": "whisper-small"}'          # repetir com "kokoro"; 926 MB e 313 MB
SANDBOX_UI_ENABLED=true uv run collector serve  # http://127.0.0.1:8000 → "Voz" → Nova conversa
```

Variáveis (`.env.example`): `VOICEBOX_URL` (padrão `http://127.0.0.1:17493`, o mesmo do app
desktop do Voicebox), `VOICEBOX_VOICE` (`kokoro:pf_dora`, voz feminina pt-BR pronta; `kokoro:pm_alex`
é masculina), `VOICEBOX_STT_MODEL` (`small`; `turbo` com GPU) e `VOICEBOX_TTS_MODEL`
(`tts-1` usa o motor da própria voz). Outro servidor local compatível com a API de áudio da OpenAI e
sem chave serve trocando só a URL. GPU AMD: `docker compose -f docker-compose.yml -f
docker-compose.rocm.yml up --build` no repositório do Voicebox. Com DNS só IPv6 no host, o build
falha no `bun install` (`DNSResolveFailed`); passa com
`docker build --network host -t debt-collection-agent-voicebox
https://github.com/jamiepine/voicebox.git#v0.7.1`, e o compose usa essa imagem.

Teste contra o Voicebox real (fala uma frase e transcreve o próprio áudio):
`uv run pytest -m live tests/integration/test_voicebox_live.py`.

## Latência medida (Voicebox em Docker, só CPU, Ryzen 7 5800X3D)

Medido em 2026-12-03 com `tests/integration/test_voicebox_live.py` e o chat no navegador:

| Etapa | Medida |
|---|---|
| STT `small`, frase de 2 a 6 s | 0,9 a 1,6 s; acerta "CPF começa com 012" |
| STT `turbo` | 3,5 a 5 s (mais preciso em acentos; só vale com GPU) |
| STT `base` | 0,3 a 0,6 s, mas ouviu o CPF como "0.02": fora para identificação |
| TTS Kokoro, resposta inteira | 3,3 s para 13,6 s de áudio; no chat, 5,8 a 8,8 s até o primeiro som |
| TTS Kokoro, frase a frase | 0,4 a 0,8 s até o primeiro som |

O turno do agente (LLM) soma por cima disso; no modo demonstração, sem LLM, levou 25 a 70 ms.
Com LLM, medido em 2026-12-04 com a mesma conversa de 5 turnos por texto (identificação, valor,
"tá muito caro", proposta de R$ 200 por mês):

| Redator (`MODEL_WRITER`) | Turno | Custo por turno |
|---|---|---|
| `anthropic:claude-opus-5-5` (padrão) | 1,4 a 5,5 s | US$ 0,004 a 0,020 |
| `anthropic:claude-haiku-5-5` | 1,0 a 3,2 s | US$ 0,0001 a 0,0006 |

Haiku acertou os valores (o guardrail confere todos), mas escreve respostas mais longas e repete
a oferta, o que pesa em voz. O padrão continua Opus; para voz,
`MODEL_WRITER=anthropic:claude-haiku-5-5` troca redator e negociador juntos. As avaliações
(`src/evals`) não foram rodadas com Haiku.

## Voz mais humana

Kokoro (82M) é o único motor que fala em tempo real em CPU, e tem só três vozes pt-BR
(`pf_dora`, `pm_alex`, `pm_santa`). Comparado em 2026-12-04 com a mesma fala de 17 s:

| Motor | Primeira frase | Fala inteira | Observação |
|---|---|---|---|
| Kokoro `pf_dora` | 0,8 s | 4 a 4,6 s | voz atual; prosódia plana |
| Qwen3-TTS CustomVoice 0.6B, voz Serena, perfil `pt` | 31 s (com carga do modelo) | 139 s | entonação natural, aceita instrução de tom; ~6× mais lento que o tempo real em CPU |

O Qwen aceita `instructions` ("tom calmo, cordial e profissional, como atendente experiente"), e o
Whisper transcreveu a fala dele sem erro. Só serve ao vivo com GPU: esta máquina tem uma AMD
RX 9070, e o Voicebox 0.7.1 tem backend ROCm 7.2 (`POST /backend/download-rocm`), não testado
aqui. Com 16 GB de RAM, deixar o Qwen carregado empurra o Kokoro para o swap: descarregar com
`POST /models/qwen-custom-voice-0.6B/unload`. Para testar a voz do Qwen:

```bash
curl -X POST localhost:17493/models/download -H 'Content-Type: application/json' \
  -d '{"model_name": "qwen-custom-voice-0.6B"}'      # 2,4 GB
curl -X POST localhost:17493/profiles -H 'Content-Type: application/json' -d '{"name": "agente-Serena",
  "language": "pt", "voice_type": "preset", "preset_engine": "qwen_custom_voice",
  "preset_voice_id": "Serena", "default_engine": "qwen_custom_voice"}'
VOICEBOX_VOICE=agente-Serena VOICEBOX_TTS_MODEL=qwen-custom-voice-0.6B SANDBOX_UI_ENABLED=true \
  uv run collector serve
```

O perfil com `language: pt` é necessário: a voz preset sozinha (`qwen_custom_voice:Serena`) fala
no idioma nativo dela (chinês).

## Telefonia

Para ligação de verdade, `pipecat_app.py` recebe os serviços prontos: STT local
(`WhisperSTTService`, sem chave) ou em nuvem (Deepgram), TTS local (`PiperTTSService`) ou em nuvem
(Cartesia, OpenAI). O transporte (telefonia SIP, WebRTC) também é escolhido por quem sobe o
processo, que roda separado da API.

## O que muda em voz


- **Orçamento de latência.** Silêncio acima de 1 a 2 s por turno soa como queda. Meta: STT final
  menos de 0,5 s, redator até 1 s, TTS com primeiro áudio em menos de 0,5 s. Medido em CPU (tabela
  acima): TTS frase a frase fica perto da meta; STT `small` passa dela (~1,5 s). Fim de fala já é
  automático (800 ms de silêncio); próximo passo: GPU ou STT por streaming.
- **Modelo menor e mais rápido** para o redator: Haiku medido acima (turno até 3,2 s em vez de
  5,5 s); falta rodar as avaliações com ele. O intérprete rodaria em paralelo à transcrição parcial.
- **Streaming.** O chat já fala frase a frase, mas só depois do guardrail conferir a resposta
  inteira; para o primeiro som sair antes do turno acabar, o guardrail passaria a conferir por
  frase. `VoiceSession` (telefonia) ainda fala a resposta inteira.
- **Números falados.** Feito em `to_speech` depois do guardrail, que ainda confere o texto escrito,
  com concordância feminina em todas as palavras. Limite: só os substantivos listados em
  `_FEMININE_NOUNS`; um número solto antes de outro substantivo feminino sai no masculino.
- **CPF ditado dígito a dígito.** O motor pede só 3 dígitos e a data de nascimento, com confirmação
  por repetição, sem ler o dado de volta a quem pode não ser o titular.
- **Resumo R11 mais curto.** Falar total, parcela e validade; o resumo completo vai por SMS ou
  e-mail.
- **Confirmação gravada.** O "sim" literal (R19) vem da transcrição; a gravação do áudio é a
  evidência do consentimento, com aviso de gravação no início da ligação.
