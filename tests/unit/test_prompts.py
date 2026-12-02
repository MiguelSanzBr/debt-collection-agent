from pathlib import Path
from string import Template

import pytest

from collector.prompts import load_prompt

REAL_ROOT = Path(__file__).parents[2] / "prompts"
VARS = {"agent_name": "Ana", "debtor_first_name": "Maria"}


def _write(root: Path, header: str, body: str = "Oi $name") -> None:
    path = root / "greet" / "0001_initial.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\n{header}\n---\n{body}\n")


FULL = 'version: "0001"\nprevious: null\ncreated_at: "2026-12-01"\nreason: "inicial"'


def test_load_renders_and_sets_id() -> None:
    prompt = load_prompt("opening", REAL_ROOT, **VARS)
    assert prompt.id == "opening@0001"
    assert "Maria" in prompt.text and "Ana" in prompt.text


def test_missing_variable_fails(tmp_path: Path) -> None:
    _write(tmp_path, FULL)
    with pytest.raises(KeyError):
        load_prompt("greet", tmp_path)


def test_header_requires_reason(tmp_path: Path) -> None:
    _write(tmp_path, FULL.replace('\nreason: "inicial"', ""))
    with pytest.raises(ValueError, match="reason"):
        load_prompt("greet", tmp_path, name="x")


def test_r6_opening_reveals_no_amount_or_creditor() -> None:
    text = load_prompt("opening", REAL_ROOT, **VARS).text
    assert "R$" not in text
    assert "Loja Exemplo" not in text
    raw = (REAL_ROOT / "opening" / "0001_initial.md").read_text()
    assert Template(raw).get_identifiers() == ["agent_name", "debtor_first_name"]
