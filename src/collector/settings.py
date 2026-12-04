from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str = "sqlite+aiosqlite:///./collector.db"
    model_interpreter: str = "anthropic:claude-haiku-5-5"
    model_interpreter_strong: str = "anthropic:claude-opus-5-5"
    model_writer: str = "anthropic:claude-opus-5-5"
    model_debtor_simulator: str = "local:gpt-oss-20b"
    model_judge: str = "local:gpt-oss-20b"
    effort_writer: str = "medium"
    effort_interpreter: str = "low"
    local_llm_base_url: str = "http://localhost:1234/v1"
    prompt_interpreter_version: str | None = None
    prompt_writer_version: str | None = None
    prompt_negotiator_version: str | None = None
    # agent: na negociação a assistente conversa e usa ferramentas do motor (padrão);
    # pipeline: intérprete → motor → redator, o fluxo das rodadas oficiais de avaliação
    negotiation_mode: Literal["agent", "pipeline"] = "agent"
    policy_version: str | None = None
    clock_offset_hours: float = 0
    clock_fixed: datetime | None = None  # ISO 8601 com offset; vence clock_offset_hours
    sandbox_ui_enabled: bool = False
    otel_endpoint: str | None = None
    trace_content: bool = False
    # voz (docs/voz.md): Voicebox local pelas rotas compatíveis com a OpenAI
    voicebox_url: str = "http://127.0.0.1:17493"
    voicebox_voice: str = "kokoro:pf_dora"  # voz pronta em pt-BR, sem clonagem
    voicebox_stt_model: str = "small"  # ~1 s por frase em CPU e acerta o CPF; turbo com GPU
    voicebox_tts_model: str = "tts-1"  # o motor da própria voz
    anthropic_api_key: SecretStr | None = None
    # shortcut: chave de desenvolvimento, definir HMAC_KEY no .env fora do dev
    hmac_key: SecretStr = SecretStr("dev-only-hmac-key-change-me")


def load_targets(path: Path = Path("targets.yaml")) -> dict[str, Any]:
    targets: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return targets
