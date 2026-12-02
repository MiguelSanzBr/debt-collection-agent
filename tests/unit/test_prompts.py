from pathlib import Path
from string import Template

import pytest

from collector.prompts import load_prompt

REAL_ROOT = Path(__file__).parents[2] / "prompts"
VARS = {"agent_name": "Ana", "debtor_first_name": "Maria"}


def _write(root: Path, header: str, body: str = "Oi $who") -> None:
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
        load_prompt("greet", tmp_path, who="x")


def test_r6_opening_reveals_no_amount_or_creditor() -> None:
    text = load_prompt("opening", REAL_ROOT, **VARS).text
    assert "R$" not in text
    assert "Loja Exemplo" not in text
    raw = (REAL_ROOT / "opening" / "0001_initial.md").read_text()
    assert Template(raw).get_identifiers() == ["agent_name", "debtor_first_name"]


def test_header_missing_or_not_mapping(tmp_path: Path) -> None:
    path = tmp_path / "greet" / "0001_initial.md"
    path.parent.mkdir(parents=True)
    for text in ("só corpo\n", "---\n- a\n- b\n---\ncorpo\n"):
        path.write_text(text)
        with pytest.raises(ValueError, match="cabeçalho"):
            load_prompt("greet", tmp_path)


def test_header_version_must_match_file_name(tmp_path: Path) -> None:
    _write(tmp_path, FULL.replace('"0001"', '"0002"'))
    with pytest.raises(ValueError, match="cabeçalho"):
        load_prompt("greet", tmp_path, who="x")


def test_writer_asks_only_for_minimum_identity_data() -> None:
    prompt = load_prompt("writer", REAL_ROOT)
    assert prompt.id == "writer@0005" and "3 primeiros dígitos" in prompt.text


def test_writer_0005_talks_like_an_attendant_without_a_numbered_menu() -> None:
    prompt = load_prompt("writer", REAL_ROOT)
    assert prompt.id == "writer@0005"
    assert 'Nunca numere nem faça menu ("Opção 1", "Opção 2")' in prompt.text
    assert "começando por" not in prompt.text and "R$ 300,00" in prompt.text


def test_interpreter_accepts_without_open_proposal() -> None:
    prompt = load_prompt("interpreter", REAL_ROOT)
    assert prompt.id == "interpreter@0006"
    assert "senão não é accept" not in prompt.text


def test_interpreter_separates_payment_form_from_option_number() -> None:
    prompt = load_prompt("interpreter", REAL_ROOT)
    assert prompt.id == "interpreter@0006" and "option_number" in prompt.text
    assert '"opção 2", "a primeira"' in prompt.text and "FORMA de pagamento" in prompt.text


def test_interpreter_0006_reads_down_payment_and_never_writes_blank_fields() -> None:
    prompt = load_prompt("interpreter", REAL_ROOT)
    assert prompt.id == "interpreter@0006"
    assert "dá de entrada para parcelar o resto é `down_payment`" in prompt.text
    assert "Nunca escreva texto vazio" in prompt.text and "deixe vazio" not in prompt.text


def test_negotiator_0004_closes_like_a_seller_without_false_urgency() -> None:
    prompt = load_prompt("negotiator", REAL_ROOT, "0004", agent_name="Ana")
    assert prompt.id == "negotiator@0004"
    assert "Como fechar" in prompt.text and "Posso já preparar" in prompt.text
    assert "nunca invente prazo" in prompt.text and "R$ 922,66" in prompt.text  # $$ rendered
    assert "Use o histórico" in prompt.text and 'forma="a_vista"' in prompt.text


def test_negotiator_0005_resumes_only_when_the_person_asks() -> None:
    prompt = load_prompt("negotiator", REAL_ROOT, "0005", agent_name="Ana")
    assert prompt.id == "negotiator@0005"
    assert "chame voltar_a_negociar com o trecho exato" in prompt.text
    assert "Nunca insista" in prompt.text


def test_negotiator_0006_reassures_and_tells_doubt_from_dispute() -> None:
    prompt = load_prompt("negotiator", REAL_ROOT, agent_name="Ana")
    assert prompt.id == "negotiator@0006"
    assert "isso é golpe?" in prompt.text and "nunca pede senha" in prompt.text
    assert "não lembro dessa loja" in prompt.text and "é dúvida, não contestação" in prompt.text
    assert "chame salvar_contraproposta de novo" in prompt.text
    assert "Nunca repita a mensagem anterior" in prompt.text
