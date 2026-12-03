# LLM local (LM Studio)

Servidor compatível com OpenAI para o prefixo `local:<modelo>` (devedor simulado, juiz e, para testes sem custo, o próprio agente nos evals e na bateria de conversas completas, `scripts/e2e_conversations.py`). Testado em 01/12/2026.

## Resumo

| Item | Valor |
|---|---|
| **Id na API** | `gpt-oss-20b` (o id `openai/gpt-oss-20b` também funciona e cai na mesma instância) |
| Modelo | OpenAI gpt-oss-20b (MoE, 20B total / ~3,6B ativos), GGUF `lmstudio-community/gpt-oss-20b-GGUF` |
| Quantização | MXFP4 (nativa do modelo) |
| Tamanho em disco | 12,11 GB |
| Contexto carregado | 16384 tokens |
| Offload | 100% na GPU (RX 9070/9070 XT, 16 GB, Vulkan) |
| VRAM em uso | ~11,3 GiB + KV cache |
| Runtime | `llama.cpp-linux-x86_64-vulkan-avx2@2.84.0` (runtimes instalados: CPU, CUDA e Vulkan; ROCm não aparece em `lms runtime ls`, e o Vulkan já enxerga os 15,92 GiB da GPU) |
| Base URL | `http://localhost:1234/v1` (sem chave; qualquer valor serve como `api_key`) |

Uso no código: `local:gpt-oss-20b` → `OpenAIChatModel("gpt-oss-20b", provider=OpenAIProvider(base_url="http://localhost:1234/v1", api_key="lm-studio"))`.

## Subir (também depois de reiniciar o PC)

Não há autostart configurado para o LM Studio e o modelo carregado não sobrevive ao reinício. Depois de ligar o PC:

```bash
~/.lmstudio/bin/lms server start      # sobe o daemon do LM Studio e a API na porta 1234 (idempotente)
~/.lmstudio/bin/lms load openai/gpt-oss-20b --gpu max -c 16384 --identifier gpt-oss-20b -y
~/.lmstudio/bin/lms ps                # deve mostrar gpt-oss-20b, contexto 16384
curl -s localhost:1234/v1/models      # deve listar gpt-oss-20b
```

O `load` leva ~1m40s na primeira vez (depois do cache de disco, bem menos). Parar: `lms unload gpt-oss-20b` e `lms server stop`.

Atenção: se o código chamar um modelo que **não** está carregado, o LM Studio faz carga automática (just-in-time) com o contexto padrão, não com 16k. Sempre rode o `lms load` acima antes dos evals.

## Resultados dos testes de fumaça

1. **`GET /v1/models`**: lista `gpt-oss-20b` (mais os modelos em disco).
2. **Chat em PT-BR**: resposta correta e fluente, 2,1 s para 75 tokens.
3. **Tool calling** (`simulate_options(monthly_amount: number, installments: integer)`, mensagem "consigo pagar 200 reais por mês em 10 vezes"): **3/3 acertos**, `finish_reason=tool_calls`, argumentos `{"monthly_amount":200,"installments":10}` (JSON válido, tipos certos), ~0,4 s cada. Ida e volta também testada: com a mensagem `role: tool` devolvida, o modelo responde em PT-BR usando o resultado (0,8 s).
4. **Velocidade**: geração ~125 tokens/s (stream, 729 tokens), primeiro token em 0,33 s; leitura de prompt ~4,6 mil tokens/s (prompt de 14.784 tokens coube nos 16k, primeiro token em 3,2 s).

## Observações

- gpt-oss é modelo de raciocínio: a resposta vem em `content` e o raciocínio em `reasoning_content`/`reasoning` (consome `completion_tokens`; não use `max_tokens` muito baixo).
- `tool_call.id` vem numérico (ex.: `"641471667"`); devolva-o como veio em `tool_call_id`.
- Paralelismo padrão do LM Studio: 4 requisições simultâneas na mesma instância.
- Não foi testado: reinício real do PC (os comandos acima seguem o comportamento observado do `lms`), `reasoning_effort` e saída estruturada.
