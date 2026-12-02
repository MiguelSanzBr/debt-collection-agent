import ast
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

# Regras sem teste `test_r<n>_...`: cada uma aponta para o teste que a cobre ou diz por que não há.
EXCEPTIONS = {
    9: "coberto por tests/unit/test_redaction.py::test_redact_processor_masks_nested_fields "
    "e tests/unit/test_turn.py (mensagens de identificação gravadas como omitidas)",
    26: "coberto por tests/unit/test_offers.py::test_r11_summary_lists_every_item, que confere "
    "as frases de reconhecimento da dívida e de baixa em 5 dias úteis no resumo",
}


def documented_rules() -> set[int]:
    text = (ROOT / "docs" / "DECISOES.md").read_text(encoding="utf-8")
    section = text.split("## Regras de negócio", 1)[-1]
    return {int(n) for n in re.findall(r"^\| R(\d+)[a-z]? \|", section, re.MULTILINE)}


def named_rule_tests() -> set[int]:
    found: set[int] = set()
    for path in (ROOT / "tests").rglob("test_*.py"):
        found |= {int(n) for n in re.findall(r"def test_r(\d+)[a-z]?_", path.read_text("utf-8"))}
    return found


def test_every_rule_has_a_test() -> None:
    rules = documented_rules()
    assert rules == set(range(1, 30)), "DECISOES.md deve listar R1 a R29"
    missing = rules - named_rule_tests() - set(EXCEPTIONS)
    assert not missing, f"regras sem teste nem exceção: {sorted(missing)}"


def test_exceptions_are_still_needed() -> None:
    assert not set(EXCEPTIONS) & named_rule_tests(), "regra já tem teste nomeado: tire da lista"


def test_cited_tests_exist() -> None:
    text = (ROOT / "docs" / "DECISOES.md").read_text(encoding="utf-8")
    section = text.split("## Regras de negócio", 1)[-1]
    missing = []
    for row in re.findall(r"^\| R\d+[a-z]? \|.*$", section, re.MULTILINE):
        path = ""
        for token in re.findall(r"`([^`]+)`", row):
            if "::" in token and token.split("::")[1].startswith("test_"):
                path, name = token.split("::")
            elif token.startswith("test_") and not token.endswith(".py"):
                name = token
            else:
                continue
            funcs = set()
            file = ROOT / "tests" / path
            if file.is_file():
                funcs = {
                    n.name
                    for n in ast.walk(ast.parse(file.read_text("utf-8")))
                    if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)
                }
            if name not in funcs:
                missing.append(f"{path}::{name}")
    assert not missing, f"testes citados que não existem: {missing}"


def _pct(x: str) -> str:
    return f"{float(x) * 100:g}%"


def policy_tables() -> str:
    """The policy tables of DECISOES.md, rendered from the YAML (immutable) policy file."""
    p = yaml.safe_load((ROOT / "policies" / "retail" / "0001.yaml").read_text("utf-8"))
    rows = [
        "| Atraso (dias) | À vista: degraus | Parcelado: degraus | "
        "Último degrau (à vista / parcelado) |",
        "|---|---|---|---|",
    ]
    for b in p["bands"]:
        days = f"{b['min_days']}–{b['max_days']}" if b["max_days"] else f"{b['min_days']}+"
        cash = " → ".join(_pct(x) for x in b["cash_steps"])
        inst = " → ".join(_pct(x) for x in b["installment_steps"])
        rows.append(
            f"| {days} | {cash} | {inst} | "
            f"{_pct(b['cash_steps'][-1])} / {_pct(b['installment_steps'][-1])} |"
        )
    w, h = p["contact_windows"], ", ".join(str(d) for d in p["holidays"])
    rows += [
        "",
        "| Parâmetro | Valor |",
        "|---|---|",
        f"| Atraso mínimo / prescrição | {p['min_delay_years']} ano / "
        f"{p['prescription_years']} anos |",
        f"| Parcelas | até {p['max_installments']} (estendido: {p['extended_max_installments']}); "
        f"parcela mínima R$ {p['min_installment'].replace('.', ',')} |",
        f"| Entrada mínima | {_pct(p['min_down_payment'])}, com vencimento em até "
        f"{p['down_payment_due_business_days']} dias úteis |",
        f"| Multa / juros | {_pct(p['late_fee'])} / {_pct(p['monthly_interest'])} ao mês |",
        f"| Validade da proposta | {p['proposal_ttl_hours']} h |",
        f"| Janela de contato | seg–sex {w['weekday'][0]}–{w['weekday'][1]}; "
        f"sáb {w['saturday'][0]}–{w['saturday'][1]}; feriados: {h} |",
        f"| Verificação de identidade | {p['max_verification_attempts']} tentativas, "
        f"bloqueio de {p['verification_lock_hours']} h |",
    ]
    return "\n".join(rows)


def test_policy_table_matches_policy_file() -> None:
    text = (ROOT / "docs" / "DECISOES.md").read_text(encoding="utf-8")
    assert policy_tables() in text, "tabela da política desatualizada em DECISOES.md"
