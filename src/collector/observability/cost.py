from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

import structlog

# Valores provisórios: conferir na página oficial de preços
# https://platform.claude.com/docs/en/about-claude/pricing
PRICE_VERSION = "2026-12-01"

log = structlog.get_logger(__name__)


@dataclass(frozen=True)
class Price:
    input: Decimal
    output: Decimal
    cache_read: Decimal
    cache_write: Decimal  # US$/MTok; fornecedores sem escrita de cache cobram 0


def _p(input: str, output: str, cache_read: str, cache_write: str = "0") -> Price:
    return Price(Decimal(input), Decimal(output), Decimal(cache_read), Decimal(cache_write))


PRICES: dict[str, Price] = {
    "anthropic:claude-opus-5-5": _p("4.00", "20.00", "0.20", "5.00"),
    "anthropic:claude-sonnet-5-5": _p("2.00", "10.00", "0.10", "2.50"),
    "anthropic:claude-haiku-5-5": _p("0.10", "0.50", "0.01", "0.125"),
    "openai:gpt-5.4-mini": _p("0.75", "4.50", "0.075"),
    "google:gemini-2.5-flash": _p("0.30", "2.50", "0.03"),
}


def _n(usage: Mapping[str, int], key: str) -> Decimal:
    return Decimal(usage.get(key, 0))


# A armadilha: cada fornecedor embute cache e raciocínio em contadores diferentes; uma fórmula
# única erra o número final sem lançar erro.
def _anthropic(p: Price, u: Mapping[str, int]) -> Decimal:
    # shortcut: assume que input_tokens do Pydantic AI JÁ INCLUI leitura e escrita de cache;
    # confirmar (ou inverter) no spike com chamada real.
    fresh = _n(u, "input_tokens") - _n(u, "cache_read_tokens") - _n(u, "cache_write_tokens")
    return (
        fresh * p.input
        + _n(u, "cache_read_tokens") * p.cache_read
        + _n(u, "cache_write_tokens") * p.cache_write
        + _n(u, "output_tokens") * p.output
    )


def _openai(p: Price, u: Mapping[str, int]) -> Decimal:
    # input inclui o cache lido; output já inclui o raciocínio
    fresh = _n(u, "input_tokens") - _n(u, "cache_read_tokens")
    return (
        fresh * p.input
        + _n(u, "cache_read_tokens") * p.cache_read
        + _n(u, "output_tokens") * p.output
    )


def _google(p: Price, u: Mapping[str, int]) -> Decimal:
    # input inclui o cache lido; thinking_tokens fica FORA de output e cobra como saída
    fresh = _n(u, "input_tokens") - _n(u, "cache_read_tokens")
    out = _n(u, "output_tokens") + _n(u, "thinking_tokens")
    return fresh * p.input + _n(u, "cache_read_tokens") * p.cache_read + out * p.output


COST_BY_VENDOR: dict[str, Callable[[Price, Mapping[str, int]], Decimal]] = {
    "anthropic": _anthropic,
    "openai": _openai,
    "google": _google,
}


def cost_micro_usd(model_spec: str, usage: Mapping[str, int]) -> int:
    vendor = model_spec.partition(":")[0]
    if vendor in ("local", "demo"):
        return 0
    price = PRICES.get(model_spec)
    if price is None or vendor not in COST_BY_VENDOR:
        log.warning("llm_price_unknown", model=model_spec)
        return 0
    # US$/MTok × tokens = micro-US$ exatos
    return int(COST_BY_VENDOR[vendor](price, usage).quantize(Decimal(1), rounding=ROUND_HALF_UP))
