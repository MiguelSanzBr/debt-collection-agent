# Operação

Tudo aqui é opcional para rodar o agente; o padrão é SQLite local, sem contêineres.

- **Docker e Postgres.** Com o `.env` criado, `docker compose up --build` (ou `make up`) sobe
  Postgres e a API em `127.0.0.1:8000` e aplica as migrações (`collector migrate`) na partida. O
  banco começa vazio: `docker compose exec api collector seed` cria os devedores. A interface de
  teste exige `SANDBOX_UI_ENABLED=true` no `.env`; sem ela, `GET /` responde 404. Fora do compose,
  Postgres é `DATABASE_URL=postgresql+asyncpg://...` mais `uv run collector migrate`.
- **Custos.** `uv run collector costs --group-by model|prompt|conversation|outcome`.
- **Métricas.** `GET /metrics` (Prometheus); painel Grafana em
  `docker compose -f docker-compose.yml -f docker-compose.metrics.yml up` (porta 3000, só
  localhost). Fora do dev local, troque o `admin/admin` do Grafana com `GRAFANA_PASSWORD`.
- **Traces.** `OTEL_ENDPOINT` liga o OpenTelemetry (um span por turno, mais os das chamadas ao
  LLM); Phoenix local com `docker compose -f docker-compose.phoenix.yml up` (`127.0.0.1:6006`).
  Prompts e respostas só entram nos spans com `TRACE_CONTENT=true` (dados pessoais; só dev).
- **Reserva do servidor.** Para modelos `anthropic:`, cada chamada pede a reserva do servidor: se o
  modelo pedido falhar, a API responde com um substituto.
- **Tabela Price.** `domain/installments.py::price_table` calcula parcelas com juros (a última
  absorve o arredondamento). É ponto de extensão: a política atual não cobra juros e as ofertas não
  a usam.
- **Modelos.** Variáveis `MODEL_*` do `.env.example` (`anthropic:`, `openai:`, `google:`,
  `local:`). Para o devedor simulado e o juiz locais, veja [`local-llm.md`](local-llm.md).
- **CI.** `.github/workflows/ci.yml` roda `make check` e a conferência dos prompts em push na main e
  em PR.
- **Não executado.** Os contêineres do Prometheus/Grafana e do Phoenix, o pipeline de voz com STT e
  TTS reais e o CI no GitHub estão escritos, mas não foram rodados.
- **Estrutura de pastas.** Veja `AGENTS.md`.
