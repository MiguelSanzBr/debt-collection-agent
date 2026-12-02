import re
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, field_validator


class Intent(StrEnum):
    PROVIDE_IDENTITY = "provide_identity"
    THIRD_PARTY = "third_party"
    ACCEPT = "accept"
    REJECT = "reject"
    PRICE_OBJECTION = "price_objection"
    MONTHLY_AMOUNT = "monthly_amount"
    PREFER_CASH = "prefer_cash"
    PREFER_INSTALLMENTS = "prefer_installments"
    ASK_INFO = "ask_info"
    DISPUTE = "dispute"
    ALREADY_PAID = "already_paid"
    VULNERABILITY = "vulnerability"
    HUMAN = "human"
    OPT_OUT = "opt_out"
    CALLBACK = "callback"
    COUNTEROFFER = "counteroffer"  # the debtor's own terms; the engine offers or saves them (R28)
    RESUME = "resume"  # back to negotiating after a handoff or a scheduled callback (R29)
    OTHER = "other"


class Signals(BaseModel):
    # No discount field on purpose (R24): the debtor never sets the discount.
    intent: Intent
    birth_date: str | None = None
    cpf_prefix: str | None = None
    monthly_amount: Decimal | None = None
    down_payment: Decimal | None = None
    installments: int | None = None
    option_number: int | None = None  # 1-based, as numbered in the interpreter context
    first_due_date: str | None = None
    callback_date: str | None = None
    vulnerability: (
        Literal["illness", "bereavement", "unemployment", "over_indebted", "other"] | None
    ) = None
    confirmation_quote: str | None = None
    reason: str | None = None
    # a total the debtor proposes ("faz por 700"): recorded for a person, never priced (R24, R28)
    counteroffer_total: Decimal | None = None

    @field_validator("*", mode="before")
    @classmethod
    def _blank_is_not_said(cls, value: object) -> object:
        # weak models write "" for a field they leave out ("deixe vazio"): that is None
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("monthly_amount", "down_payment", "counteroffer_total", mode="before")
    @classmethod
    def _brazilian_amount(cls, value: object) -> object:
        # "R$ 1.000" failed validation and "1.000" read as R$ 1,00
        if not isinstance(value, str):
            return value
        text = re.sub(r"R\$|\s", "", value)
        if "," in text:
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", text):
            text = text.replace(".", "")
        return text or None

    @field_validator("installments", "option_number", mode="before")
    @classmethod
    def _count(cls, value: object) -> object:
        # "3x", "3 parcelas", "opção 2"
        if isinstance(value, str) and (
            m := re.fullmatch(r"\D*(\d+)\s*(?:x|vezes|parcelas?)?\s*", value)
        ):
            return m[1]
        return value
