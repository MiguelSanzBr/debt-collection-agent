from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel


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
