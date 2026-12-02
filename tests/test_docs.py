import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Regras sem teste `test_r<n>_...`: cada uma aponta para o teste que a cobre ou diz por que não há.
EXCEPTIONS = {
    9: "coberto por tests/unit/test_redaction.py::test_redact_processor_masks_nested_fields "
    "e tests/unit/test_turn.py (mensagens de identificação gravadas como omitidas)",
    10: "conduta do redator: regra no prompt do redator e atacada nos evals de manipulação; "
    "o guardrail só confere valores, então não há teste unitário da frase em si",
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
    assert rules == set(range(1, 28)), "DECISOES.md deve listar R1 a R27"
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
