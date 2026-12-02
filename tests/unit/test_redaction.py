import structlog

from collector.observability.redaction import hmac_id, mask_cpf, mask_phone, redact_processor


def test_mask_cpf() -> None:
    assert mask_cpf("123.456.789-09") == "123.***.***-**"
    assert mask_cpf("cpf 12345678909 ok") == "cpf 123.***.***-** ok"


def test_mask_phone() -> None:
    assert mask_phone("(11) 91234-5678") == "(11) *****-****"
    assert mask_phone("ligue 11 1234-5678") == "ligue (11) *****-****"


def test_hmac_id_is_stable_and_keyed() -> None:
    assert hmac_id(b"k", "123") == hmac_id(b"k", "123")
    assert hmac_id(b"k", "123") != hmac_id(b"j", "123")
    assert "123" not in hmac_id(b"k", "123")


def test_redact_processor_masks_nested_fields() -> None:
    event = {
        "event": "cliente 123.456.789-09",
        "ctx": {"tel": "(11) 91234-5678", "itens": ["a", {"cpf": "12345678909"}]},
        "n": 7,
    }
    out = redact_processor(structlog.get_logger(), "info", event)
    assert out["event"] == "cliente 123.***.***-**"
    assert out["ctx"]["tel"] == "(11) *****-****"
    assert out["ctx"]["itens"][1]["cpf"] == "123.***.***-**"
    assert out["n"] == 7


def test_redact_processor_preserves_hmac_ids() -> None:
    for i in range(5000):
        ident = hmac_id(b"k", str(i))
        out = redact_processor(None, "info", {"event": "x", "id": ident, "l": [ident]})
        assert out["id"] == ident and out["l"] == [ident]


def test_configured_logs_hide_locals_and_mask_personal_data(capsys) -> None:
    from collector.observability.logging import configure_logging

    configure_logging()
    configure_logging()  # idempotent
    log = structlog.get_logger("t")
    try:
        cpf = "123.456.789-00"
        raise ValueError(f"cpf {cpf}")
    except ValueError:
        log.exception("decision_failed")
    log.info("msg", text="meu cpf 123.456.789-00")
    captured = capsys.readouterr()
    out = captured.out + captured.err
    assert "decision_failed" in out and "msg" in out
    assert "123.456.789" not in out and "cpf =" not in out
    assert "123.***.***-**" in out
