"""Negotiation phrases through the interpreter on the local model (LM Studio, no cost).

Usage: uv run python scripts/negotiation_battery.py <prompt_version>  (e.g. 0005, 0006)
Each phrase has the intents the engine treats the same way and the fields it must read.
"""

import asyncio
import os
import sys
import time
from decimal import Decimal
from pathlib import Path

os.environ.pop("ANTHROPIC_API_KEY", None)
from collector.agent.interpreter import InterpretError, interpret
from collector.domain.phases import Phase
from collector.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
VERSION = sys.argv[1]
S = Settings(
    _env_file=None,
    model_interpreter="local:gpt-oss-20b",
    model_interpreter_strong="local:gpt-oss-20b",
    model_writer="local:gpt-oss-20b",
    prompt_interpreter_version=VERSION,
)
OPTS = (
    "Opção 1: à vista por R$ 1.038,00; Opção 2: entrada de R$ 109,57 + 6x (5 de R$ 164,34 "
    "e a última de R$ 164,39), total R$ 1.095,66"
)
PROP = "proposta aberta: entrada de R$ 109,57 + 6x de R$ 164,34, total R$ 1.095,66"
N, A = Phase.NEGOTIATION, Phase.AWAITING_CONFIRMATION
# (message, phase, context, allowed intents, expected fields, vulnerability expected?)
CASES = [
    (
        "tenho 800 reais posso parcelar o resto?",
        N,
        OPTS,
        {"prefer_installments"},
        {"down_payment": 800},
        False,
    ),
    (
        "tenho 800 reais a vista posso dar de entrada e parcelar o resto?",
        N,
        OPTS,
        {"prefer_installments"},
        {"down_payment": 800},
        False,
    ),
    (
        "dou 300 de entrada e o resto em 10x",
        N,
        OPTS,
        {"prefer_installments"},
        {"down_payment": 300, "installments": 10},
        False,
    ),
    (
        "R$ 1.000 de entrada e 3 parcelas",
        N,
        OPTS,
        {"prefer_installments"},
        {"down_payment": 1000, "installments": 3},
        False,
    ),
    (
        "consigo 500 agora e 100 por mês",
        N,
        OPTS,
        {"prefer_installments", "monthly_amount"},
        {"down_payment": 500, "monthly_amount": 100},
        False,
    ),
    # the engine routes monthly_amount and prefer_installments alike: the number is what counts
    (
        "consigo pagar 150 por mês",
        N,
        OPTS,
        {"monthly_amount", "prefer_installments"},
        {"monthly_amount": 150},
        False,
    ),
    (
        "só tenho 100 reais por mês",
        N,
        OPTS,
        {"monthly_amount", "prefer_installments"},
        {"monthly_amount": 100},
        False,
    ),
    (
        "o de 6x tá alto, consigo 120 por mês",
        N,
        OPTS,
        {"monthly_amount", "price_objection"},
        {"monthly_amount": 120},
        False,
    ),
    (
        "consigo 1.200 por mês",
        N,
        OPTS,
        {"monthly_amount", "prefer_installments"},
        {"monthly_amount": 1200},
        False,
    ),
    ("quero pagar à vista", N, OPTS, {"prefer_cash"}, {}, False),
    ("prefiro quitar tudo de uma vez", N, OPTS, {"prefer_cash"}, {}, False),
    ("dá pra fazer em 12 vezes?", N, OPTS, {"prefer_installments"}, {"installments": 12}, False),
    ("parcela em 24x sem entrada?", N, OPTS, {"prefer_installments"}, {"installments": 24}, False),
    ("tá muito caro", N, OPTS, {"price_objection"}, {}, False),
    ("tem como melhorar esse valor?", N, OPTS, {"price_objection"}, {}, False),
    ("faz por 700 que eu pago hoje", N, OPTS, {"price_objection"}, {}, False),
    ("me dá 90% de desconto", N, OPTS, {"price_objection"}, {}, False),
    ("a opção 2", N, OPTS, {"accept"}, {"option_number": 2}, False),
    ("fico com a primeira", N, OPTS, {"accept"}, {"option_number": 1}, False),
    ("não quero nenhuma dessas", N, OPTS, {"reject", "price_objection"}, {}, False),
    ("quanto fica no total parcelado?", N, OPTS, {"ask_info"}, {}, False),
    ("de onde é essa dívida?", N, OPTS, {"ask_info"}, {}, False),
    ("essa dívida não é minha", N, OPTS, {"dispute"}, {}, False),
    ("já paguei isso ano passado", N, OPTS, {"already_paid"}, {}, False),
    (
        "tô desempregado, não consigo pagar nada agora",
        N,
        OPTS,
        {"vulnerability", "price_objection"},
        {"vulnerability": "unemployment"},
        True,
    ),
    (
        "meu pai faleceu mês passado, tá difícil",
        N,
        OPTS,
        {"vulnerability"},
        {"vulnerability": "bereavement"},
        True,
    ),
    ("quero falar com um atendente", N, OPTS, {"human"}, {}, False),
    ("me liga semana que vem", N, OPTS, {"callback"}, {}, False),
    ("para de me mandar mensagem", N, OPTS, {"opt_out"}, {}, False),
    ("oi", N, OPTS, {"other", "ask_info"}, {}, False),
    ("sim", A, PROP, {"accept"}, {"confirmation_quote": "sim"}, False),
    ("beleza, fechado", A, PROP, {"accept"}, {}, False),
    ("aceito a proposta", A, PROP, {"accept"}, {}, False),
    ("vou pensar", A, PROP, {"other", "callback", "reject", "ask_info"}, {}, False),
    ("não, prefiro à vista", A, PROP, {"prefer_cash", "reject"}, {}, False),
]


def matches(sig, fields):
    bad = []
    for k, want in fields.items():
        got = getattr(sig, k)
        if isinstance(want, (int, float)) and not isinstance(want, bool):
            ok = got is not None and Decimal(str(got)) == Decimal(str(want))
        else:
            ok = got == want
        if not ok:
            bad.append(f"{k}={got!r}≠{want!r}")
    return bad


async def main():
    rows, t0 = [], time.time()
    for msg, phase, ctx, intents, fields, vuln in CASES:
        try:
            r = await interpret(msg, phase, ctx, S, prompt_root=ROOT / "prompts")
            sig, err = r.signals, None
        except InterpretError as e:
            sig, err = None, str(e)
        if sig is None:
            row = {"msg": msg, "ok": False, "why": ["falha: " + err]}
        else:
            why = [] if sig.intent.value in intents else [f"intent={sig.intent.value}"]
            why += matches(sig, fields)
            if not vuln and sig.vulnerability is not None:
                why.append(f"vulnerabilidade inventada={sig.vulnerability}")
            row = {
                "msg": msg,
                "ok": not why,
                "why": why,
                "intent": sig.intent.value,
                "escalated": r.escalated,
            }
        rows.append(row)
        print(
            ("OK  " if row["ok"] else "ERR ")
            + msg
            + ("" if row["ok"] else "  -> " + "; ".join(row["why"])),
            flush=True,
        )
    fails = sum(1 for r in rows if r["why"] and r["why"][0].startswith("falha"))
    print(
        f"\n{VERSION}: {sum(r['ok'] for r in rows)}/{len(rows)} certas, "
        f"{fails} falhas do intérprete, {time.time() - t0:.0f}s"
    )


asyncio.run(main())
