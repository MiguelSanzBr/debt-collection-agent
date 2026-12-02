from collector.domain.engine import MISSING, Action, Decision


def _listed(facts: dict[str, str], prefix: str) -> str:
    label = "Opção" if prefix == "option:" else "Dívida"  # numbered as the interpreter context does
    items = [v for k, v in facts.items() if k.startswith(prefix)]
    return "; ".join(f"{label} {i}: {v}" for i, v in enumerate(items, 1))


def _offers(facts: dict[str, str]) -> str:
    asks = []
    if "offer_human" in facts:
        asks.append("falar com um atendente")
    if "offer_callback" in facts:
        asks.append("agendar um retorno")
    return f" Se preferir, posso também {' ou '.join(asks)}." if asks else ""


def _options_lead(facts: dict[str, str]) -> str:
    if down := facts.get("debtor_down_payment"):
        asked = f"entrada de {down}"
    elif monthly := facts.get("debtor_monthly_amount"):
        asked = f"{monthly} por mês"
    else:
        return "Posso oferecer: "
    if "missing" in facts:
        return f"Com {asked} não consigo montar um parcelamento. O que posso oferecer: "
    return f"Com {asked}, consigo assim: "


def _clarify(facts: dict[str, str]) -> str:
    reason = facts.get("reason", "")
    if reason == "ambiguous_option":
        return f"Não ficou claro qual opção você quer. Temos {_listed(facts, 'option:')}. Qual?"
    if reason == "no_explicit_yes":
        return "Para fechar o acordo preciso de um sim claro. Posso confirmar?"
    if reason == "first_due_out_of_range":
        due = facts.get("first_due_out_of_range", "")
        return f"O primeiro vencimento precisa ser {due}. Qual data prefere?"
    if reason == "callback_date_invalid":
        return (
            "Não consegui entender a data do retorno. Pode informar uma data futura (dd/mm/aaaa)?"
        )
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
        f"tentativa(s). Confira e envie de novo, assim: {EXAMPLE}.",
        Action.IDENTITY_LOCKED: "Não consegui confirmar sua identidade, então vou encerrar por "
        f"aqui. Por segurança, você poderá tentar de novo em {f.get('lock_hours')} horas.",
        Action.CLOSE_THIRD_PARTY: "Entendi, obrigada. Peço que o titular entre em contato "
        "conosco. Até logo.",
        Action.PRESENT_OFFER: f"Identidade confirmada, obrigada. Falo em nome de "
        f"{f.get('creditor')} (CNPJ {f.get('creditor_cnpj')}). {_listed(f, 'debt:')}. "
        f"Posso oferecer: {_listed(f, 'option:')}. Qual você prefere?",
        Action.PRESENT_OPTIONS: f"{_options_lead(f)}{_listed(f, 'option:')}. Qual você "
        f"prefere?{_offers(f)}",
        Action.FLOOR_REACHED: f"Esta é a condição que tenho disponível: {_listed(f, 'option:')}."
        f"{_offers(f)}",
        Action.PROPOSE: f"{f.get('summary')}\n"
        "Posso confirmar o acordo? Responda sim para confirmar.",
        Action.CONFIRM: f"Acordo confirmado! {f.get('summary')}\n{_payment(f)}\n"
        f"Pix copia e cola: {f.get('pix_code')}",
        Action.CLARIFY: _clarify(f),
        Action.INFO: f"{f['summary']}" if "summary" in f else _listed(f, "option:"),
        Action.HANDOFF: "Vou encaminhar sua conversa para um atendente, que continuará daqui. "
        "Obrigada.",
        Action.CALLBACK: f"Combinado, entraremos em contato em {f.get('callback_date')}.",
        Action.OPT_OUT: "Entendido, não vamos mais entrar em contato por aqui. Obrigada.",
    }
    text = texts[decision.action]
    return text + _offers(f) if decision.action == Action.INFO else text
