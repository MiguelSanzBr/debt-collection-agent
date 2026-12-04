from collector.domain.engine import MISSING, Action, Decision


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else "; ".join(items[:-1]) + " ou " + items[-1]


def _options(facts: dict[str, str]) -> list[tuple[str, str]]:
    # keys "option:cash:0" / "option:inst:0:6", in the order the interpreter numbers them; the
    # discount, when the engine gives one, is the real argument to sell with
    return [
        (k.split(":")[1], v + _discount(facts.get("desconto:" + k.removeprefix("option:"))))
        for k, v in facts.items()
        if k.startswith("option:")
    ]


def _discount(pct: str | None) -> str:
    return f" ({pct} de desconto)" if pct else ""


def _choices(facts: dict[str, str]) -> str:
    """Options as a sentence a person would say, not an "Opção 1 / Opção 2" menu."""
    options = _options(facts)
    if not options:
        return ""
    if all(kind == "inst" for kind, _ in options):
        return "parcelar assim: " + _join([text for _, text in options])
    return _join([("pagar " if kind == "cash" else "parcelar com ") + t for kind, t in options])


def _question(facts: dict[str, str]) -> str:
    return (
        "Posso preparar a proposta?"
        if len(_options(facts)) == 1
        else "Qual delas eu já preparo para você?"
    )


def _debts(facts: dict[str, str]) -> str:
    debts = [v for k, v in facts.items() if k.startswith("debt:")]
    if len(debts) == 1:
        return f"A dívida está assim: {debts[0]}."
    listed = "; ".join(f"a {i}ª com {v}" for i, v in enumerate(debts, 1))
    return f"São {len(debts)} dívidas: {listed}."


def _offers(facts: dict[str, str]) -> str:
    asks = []
    if "offer_human" in facts:
        asks.append("falar com um atendente")
    if "offer_callback" in facts:
        asks.append("agendar um retorno")
    return f" Se preferir, posso também {' ou '.join(asks)}." if asks else ""


def _present_options(facts: dict[str, str]) -> str:
    if total := facts.get("counteroffer_total"):  # R28: a short total, offered as the entrada
        return (
            f"Por {total} no total não consigo fechar, mas dá para usar esse valor como entrada: "
            f"você pode {_choices(facts)}. {_question(facts)}{_offers(facts)}"
        )
    if down := facts.get("debtor_down_payment"):
        asked = f"entrada de {down}"
        if not any(down in text for _, text in _options(facts)):  # raised to the minimum
            return (
                f"Com {asked} não consigo fechar, mas você pode {_choices(facts)}. "
                f"{_question(facts)}{_offers(facts)}"
            )
    elif monthly := facts.get("debtor_monthly_amount"):
        asked = f"{monthly} por mês"
    else:
        lead = "Consegui melhorar para você: você" if "improved" in facts else "Você"
        return f"{lead} pode {_choices(facts)}. {_question(facts)}{_offers(facts)}"
    if "missing" in facts:
        return (
            f"Com {asked} não consigo fechar, mas o mais perto que consigo é {_choices(facts)}. "
            f"{_question(facts)}{_offers(facts)}"
        )
    return f"Dá sim! Com {asked}, você pode {_choices(facts)}. {_question(facts)}{_offers(facts)}"


def _clarify(facts: dict[str, str]) -> str:
    reason = facts.get("reason", "")
    if reason == "ambiguous_option":
        return f"Só para eu não errar: você prefere {_choices(facts)}?"
    if reason == "no_explicit_yes":
        return "Para fechar o acordo preciso de um sim claro. Posso confirmar?"
    if reason == "first_due_out_of_range":
        due = facts.get("first_due_out_of_range", "")
        return f"O primeiro vencimento precisa ser {due}. Qual data prefere?"
    if reason == "callback_date_invalid":
        return (
            "Não consegui entender a data do retorno. Pode informar uma data futura (dd/mm/aaaa)?"
        )
    if reason == "resume_unclear":
        return "Quer que eu retome a negociação por aqui?"
    if reason == "installments_differ":
        summary = facts.get("summary", "")
        return f"O número de parcelas difere da proposta: {summary} Mantém essa ou escolhe outra?"
    return "Não entendi bem. Pode explicar de outra forma?"


def _payment(facts: dict[str, str]) -> str:
    amount, due = facts.get("down_payment"), facts.get("first_due")
    if facts.get("payment") == "à vista":
        return f"Pagamento à vista de {amount}, com vencimento em {due}."
    return f"Entrada de {amount}, com primeiro vencimento em {due}."


EXAMPLE = "“Nasci em DD/MM/AAAA e meu CPF começa com XXX”"
ONLY_EXAMPLE = {MISSING[0]: "“Nasci em DD/MM/AAAA”", MISSING[1]: "“Meu CPF começa com XXX”"}


def _ask_identity(facts: dict[str, str]) -> str:
    if faltou := facts.get("faltou"):
        example = ONLY_EXAMPLE.get(faltou, EXAMPLE)
        verb = "falta" if faltou == MISSING[0] else "faltam"  # "os 3 dígitos" is plural
        return f"Ainda não consegui confirmar: {verb} {faltou}. Pode mandar assim: {example}."
    return (
        "Para continuar, preciso confirmar sua identidade. Envie sua data de nascimento "
        f"completa e os 3 primeiros dígitos do CPF, assim: {EXAMPLE}."
    )


def template_reply(decision: Decision, extra_facts: dict[str, str]) -> str:
    f = decision.facts | extra_facts
    texts = {
        Action.ASK_IDENTITY: _ask_identity(f),
        Action.IDENTITY_FAILED: f"Os dados não conferem. Você ainda tem {f.get('attempts_left')} "
        f"tentativa{'' if f.get('attempts_left') == '1' else 's'}. Confira e envie de novo, "
        f"assim: {EXAMPLE}.",
        Action.IDENTITY_LOCKED: "Não consegui confirmar sua identidade, então vou encerrar por "
        f"aqui. Por segurança, você poderá tentar de novo em {f.get('lock_hours')} horas.",
        Action.CLOSE_THIRD_PARTY: "Entendi, obrigada. Peço que o titular entre em contato "
        "conosco. Até logo.",
        Action.PRESENT_OFFER: "Obrigada, identidade confirmada! Falo em nome de "
        f"{f.get('creditor')} (CNPJ {f.get('creditor_cnpj')}). {_debts(f)} Para resolver, você "
        f"pode {_choices(f)}. {_question(f)}",
        Action.PRESENT_OPTIONS: _present_options(f),
        Action.FLOOR_REACHED: f"A condição que tenho para você é {_choices(f)}. {_question(f)}"
        f"{_offers(f)}",
        Action.PROPOSE: f"Perfeito! Confira o resumo do acordo:\n{f.get('summary')}\n"
        "Se estiver tudo certo, responda “sim” que eu confirmo.",
        Action.CONFIRM: f"Pronto, acordo confirmado! {f.get('summary')}\n{_payment(f)}\n"
        f"Para pagar, use o Pix copia e cola: {f.get('pix_code')}",
        Action.CLARIFY: _clarify(f),
        Action.COUNTEROFFER: "Entendi a sua proposta. Vou registrá-la para a nossa equipe "
        "analisar, e em breve você recebe um retorno por aqui. Obrigada!",
        Action.INFO: f"{f['summary']}" if "summary" in f else f"Você pode {_choices(f)}.",
        Action.HANDOFF: "Vou encaminhar sua conversa para um atendente, que continuará daqui. "
        "Obrigada.",
        Action.CALLBACK: f"Combinado, entraremos em contato em {f.get('callback_date')}.",
        Action.OPT_OUT: "Entendido, não vamos mais entrar em contato por aqui. Obrigada.",
        Action.RESUME: "Combinado, vamos retomar a negociação por aqui.",
    }
    text = texts[decision.action]
    return text + _offers(f) if decision.action == Action.INFO else text
