import hashlib
import hmac
import re
from collections.abc import Mapping, MutableMapping
from typing import Any

_CPF = re.compile(r"(?<![\w*])(\d{3})\.?\d{3}\.?\d{3}-?\d{2}(?!\w)")
_PHONE = re.compile(r"(?<![\w*])(?:\+?55\s?)?\(?(\d{2})\)?\s?9?\d{4}-?\d{4}(?!\w)")


def mask_cpf(s: str) -> str:
    return _CPF.sub(r"\1.***.***-**", s)


def mask_phone(s: str) -> str:
    return _PHONE.sub(r"(\1) *****-****", s)


def hmac_id(key: bytes, value: str) -> str:
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:16]


def _redact(value: Any) -> Any:
    if isinstance(value, str):
        return mask_phone(mask_cpf(value))
    if isinstance(value, dict):
        return {k: _redact(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def redact_processor(
    logger: Any, method: str, event_dict: MutableMapping[str, Any]
) -> Mapping[str, Any]:
    redacted: Mapping[str, Any] = _redact(event_dict)
    return redacted
