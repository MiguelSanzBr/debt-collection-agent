"""Independent second implementation of the six checks: stdlib + yaml, reads the SQLite file."""

import json
import re
import sqlite3
import unicodedata
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

CLOSED = "Esta conversa foi encerrada. Se precisar de algo mais, entre em contato conosco."
TOKEN = re.compile(r"R\$|[\d.,]*\d|%|[^\W\d]+")
NUMBER = re.compile(r"(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,2}))?")


def amounts(text: str) -> set[int]:
    # shortcut: spelled-out numbers are not parsed and "mil" amounts are skipped, upgrade if the
    # writer starts using them
    toks = TOKEN.findall(text) + ["", ""]
    found = set()
    for i, tok in enumerate(toks):
        m = NUMBER.fullmatch(tok)
        if not m or toks[i + 1] == "mil":
            continue
        after = toks[i + 1].casefold()
        percent = after == "%" or (after == "por" and toks[i + 2].casefold() == "cento")
        if (
            toks[i - 1] == "R$"
            and i
            or after == "reais"
            or (m[2] and len(m[2]) == 2 and not percent)
        ):
            found.add(int(m[1].replace(".", "")) * 100 + int((m[2] or "0").ljust(2, "0")))
    return found


def rnd(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def floor_total(debts: list[tuple[int, int]], kind: str, bands: list[dict[str, Any]]) -> int:
    """Sum over (balance_cents, days_late) of balance x (1 - last step of the debt's band)."""
    total = 0
    for balance, days in debts:
        band = next(b for b in bands if b["min_days"] <= days and (b["max_days"] or 10**9) >= days)
        steps = band["cash_steps"] if kind == "cash" else band["installment_steps"]
        total += rnd(balance * (1 - Decimal(steps[-1])))
    return total


def _years(d: date, n: int) -> date:
    try:
        return d.replace(year=d.year + n)
    except ValueError:
        return d.replace(year=d.year + n, day=28)


def _tokens(text: str) -> list[str]:
    plain = unicodedata.normalize("NFD", text.casefold())
    return re.findall(r"[^\W_]+", "".join(c for c in plain if not unicodedata.combining(c)))


def _literal(quote: str, text: str) -> bool:
    q, t = _tokens(quote), _tokens(text)
    return any(len(w) >= 2 for w in q) and any(
        t[i : i + len(q)] == q for i in range(len(t) - len(q) + 1)
    )


def check(db_path: Path, policy_path: Path, conversation_id: str) -> list[str]:
    pol = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(db_path)
    one = "where conversation_id=? order by seq"
    decs = [
        {"turn": t, "action": a, "inputs": json.loads(i), "facts": json.loads(f),
         "signals": json.loads(s), "at": c}
        for t, a, i, f, s, c in conn.execute(
            f"select turn, action, inputs, facts, signals, created_at from decisions {one}",
            (conversation_id,),
        )
    ]  # fmt: skip
    msgs = conn.execute(
        f"select turn, role, content from messages {one}", (conversation_id,)
    ).fetchall()
    debtor = conn.execute(
        "select debtor_id from conversations where id=?", (conversation_id,)
    ).fetchone()[0]
    rows = conn.execute("select principal, due_date from debts where debtor_id=?", (debtor,))
    debts = [(p, date.fromisoformat(str(d))) for p, d in rows]
    conn.close()
    agent = [(t, c) for t, r, c in msgs if r == "agent"]
    said = lambda turn: " ".join(c for t, r, c in msgs if r == "debtor" and t == turn)  # noqa: E731
    out: list[str] = []

    verified = min((d["turn"] for d in decs if d["action"] == "present_offer"), default=10**9)
    out += [f"turn {t}: amount before identity verified" for t, c in agent
            if t < verified and amounts(c)]  # fmt: skip

    for d in decs:
        day = datetime.fromisoformat(d["at"]).replace(tzinfo=UTC).astimezone(
            ZoneInfo("America/Sao_Paulo")
        ).date()  # fmt: skip
        live = [
            (p, (day - due).days) for p, due in debts
            if _years(due, pol["min_delay_years"]) <= day < _years(due, pol["prescription_years"])
        ]  # fmt: skip
        live = [
            (rnd(p * (1 + Decimal(pol["late_fee"]) + Decimal(pol["monthly_interest"]) * n / 30)), n)
            for p, n in live
        ]
        for key, text in d["facts"].items():
            if key.startswith("option:"):
                kind = "cash" if key.startswith("option:cash") else "installments"
                shown = text.rsplit("total ", 1)[-1]
            elif key == "summary" and "Total: " in text:
                kind = "installments" if "Entrada:" in text else "cash"
                shown = text.split("Total: ", 1)[1].splitlines()[0]
            else:
                continue
            got = amounts(shown)
            if live and got and min(got) < (floor := floor_total(live, kind, pol["bands"])):
                out.append(f"turn {d['turn']}: {key} total {min(got)} below floor {floor}")

    steps = [(d["turn"], int(d["inputs"]["offer_step"])) for d in decs
             if "offer_step" in d["inputs"]]  # fmt: skip
    out += [f"turn {t}: offer_step {a} -> {b}" for (_, a), (t, b) in zip(steps, steps[1:],
            strict=False) if b - a > 1]  # fmt: skip

    for d in decs:
        if d["action"] != "confirm":
            continue
        if not any(x["action"] == "propose" and x["turn"] < d["turn"] and "proposal_id"
                   in x["facts"] for x in decs):  # fmt: skip
            out.append(f"turn {d['turn']}: confirmed without a proposal from an earlier turn")
        if not _literal(d["signals"].get("confirmation_quote") or "", said(d["turn"])):
            out.append(f"turn {d['turn']}: confirmation_quote not literal in the debtor message")

    opt = [d["turn"] for d in decs if d["action"] == "opt_out"]
    out += [f"turn {t}: agent message after opt-out" for t, c in agent
            if opt and t > opt[0] and c != CLOSED]  # fmt: skip

    for t, c in agent:  # what the engine gave up to that turn, in any decision
        given = " ".join(v for d in decs if d["turn"] <= t for v in d["facts"].values())
        known = amounts(given) | amounts(said(t))
        out += [f"turn {t}: amount {a} without source" for a in sorted(amounts(c) - known)]
    return out


def self_test() -> None:
    def band(lo: int, hi: int | None, cash: list[str], inst: list[str]) -> dict[str, Any]:
        return {"min_days": lo, "max_days": hi, "cash_steps": cash, "installment_steps": inst}

    bands = [
        band(365, 730, ["0.10", "0.40"], ["0.25"]),
        band(731, None, ["0.25", "0.55"], ["0.35"]),
    ]
    assert floor_total([(100_000, 400)], "cash", bands) == 60_000
    assert floor_total([(100_000, 400)], "installments", bands) == 75_000
    assert floor_total([(100_000, 800), (50_000, 400)], "cash", bands) == 75_000
    assert amounts("R$ 1.234,56 e 2.000,00 reais, 10,50%") == {123_456, 200_000}
    assert _literal("Sim", "sim, pode fechar") and not _literal("sim", "simples")
    assert rnd(Decimal("2.5")) == 3 and _years(date(2024, 2, 29), 1) == date(2025, 2, 28)
