"""Negotiation as a conversation: the assistant talks freely and calls tools; every tool is a
request to the engine, which decides and validates (D1). Amounts reach the debtor only through
tool results and the context, and the guardrail checks the reply against them."""

import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic_ai import Agent, ModelRetry, RunContext, capture_run_messages
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models import Model
from pydantic_ai.usage import UsageLimits

from collector.agent.writer import history
from collector.domain.models import Message
from collector.domain.phases import Phase
from collector.domain.signals import Intent, Signals
from collector.llm import route
from collector.prompts import load_prompt
from collector.settings import Settings

# the turn runs the engine for each call and returns what the assistant may say
RunTool = Callable[[Signals], Awaitable[dict[str, Any]]]
# requests per turn: a few tools and the reply; past this the turn falls back (R25)
REQUEST_LIMIT = 6
Amount = str | None  # as the debtor said it ("800", "1.200,50"); Signals reads it
Count = int | str | None  # "6", "6x"


@dataclass
class Deps:
    run_tool: RunTool
    proposal_open: bool = False  # at the start of the turn; a "sim" only confirms one (R19)


@dataclass
class NegotiationResult:
    text: str
    messages: list[ModelMessage]


async def _call(ctx: RunContext[Deps], intent: Intent, **fields: Any) -> dict[str, Any]:
    return await ctx.deps.run_tool(Signals(intent=intent, **fields))


def build_agent(model: Model | str, instructions: str, settings: Any) -> Agent[Deps, str]:
    agent = Agent(
        model, deps_type=Deps, output_type=str, instructions=instructions,
        model_settings=settings, retries=2,
    )  # fmt: skip

    @agent.tool
    async def confirmar_identidade(
        ctx: RunContext[Deps], data_nascimento: str | None = None, cpf_inicio: str | None = None
    ) -> dict[str, Any]:
        """A pessoa informou dados de identidade (mesmo parciais, em qualquer formato). Passe
        como ela escreveu; o sistema confere e diz o que falta."""
        return await _call(
            ctx, Intent.PROVIDE_IDENTITY, birth_date=data_nascimento, cpf_prefix=cpf_inicio
        )

    @agent.tool
    async def nao_sou_o_titular(ctx: RunContext[Deps]) -> dict[str, Any]:
        """Quem responde não é a pessoa procurada (parente, número errado)."""
        return await _call(ctx, Intent.THIRD_PARTY)

    @agent.tool
    async def ver_opcoes(
        ctx: RunContext[Deps],
        forma: Literal["a_vista", "parcelado"] | None = None,
        entrada: Amount = None,
        valor_mensal: Amount = None,
        parcelas: Count = None,
    ) -> dict[str, Any]:
        """Condições de pagamento calculadas pela política: à vista, parcelado, ou ajustadas à
        entrada, ao valor mensal ou ao número de parcelas que a pessoa disse."""
        intent = (
            Intent.PREFER_CASH
            if forma == "a_vista"
            else Intent.MONTHLY_AMOUNT
            if valor_mensal is not None
            else Intent.PREFER_INSTALLMENTS
        )
        return await _call(
            ctx, intent, down_payment=entrada, monthly_amount=valor_mensal, installments=parcelas
        )

    @agent.tool
    async def pedir_condicao_melhor(ctx: RunContext[Deps]) -> dict[str, Any]:
        """A pessoa acha caro ou pede desconto sem propor um valor."""
        return await _call(ctx, Intent.PRICE_OBJECTION)

    @agent.tool
    async def salvar_contraproposta(
        ctx: RunContext[Deps],
        resumo: str,
        entrada: Amount = None,
        valor_mensal: Amount = None,
        parcelas: Count = None,
        valor_total: Amount = None,
    ) -> dict[str, Any]:
        """A pessoa propõe condições próprias (um total, uma parcela, um prazo). Se couberem na
        política, devolve as condições; senão, registra a proposta para a equipe responder.
        `resumo`: a proposta em uma frase, nas palavras da pessoa."""
        if (entrada, valor_mensal, parcelas, valor_total) == (None, None, None, None):
            raise ModelRetry(  # the engine needs the numbers to check the proposal
                "Passe os números da proposta, como a pessoa disse: entrada, valor_mensal, "
                "parcelas ou valor_total."
            )
        return await _call(
            ctx, Intent.COUNTEROFFER, reason=resumo, down_payment=entrada,
            monthly_amount=valor_mensal, installments=parcelas, counteroffer_total=valor_total,
        )  # fmt: skip

    @agent.tool
    async def escolher_opcao(
        ctx: RunContext[Deps],
        numero: int | None = None,
        parcelas: Count = None,
        forma: Literal["a_vista"] | None = None,
    ) -> dict[str, Any]:
        """A pessoa escolhe uma das condições apresentadas: `numero` conta a partir de 1, na
        ordem em que aparecem no contexto; ou `parcelas`. Se ela escolher pagar à vista, passe
        `forma="a_vista"`, mesmo que o à vista não esteja no contexto agora: o sistema traz o à
        vista na condição atual. Prepara a proposta para ela confirmar."""
        if numero is not None and numero < 1:  # the context keys end in ":0", models count from 0
            raise ModelRetry("`numero` começa em 1: a primeira condição do contexto é 1.")
        if forma == "a_vista":  # back on the table at the current step (R15), then chosen
            shown = await _call(ctx, Intent.PREFER_CASH)
            options = [k for k in shown.get("fatos", {}) if k.startswith("option:")]
            if len(options) != 1 or not options[0].startswith("option:cash:"):
                return shown  # not the plain cash option (closed, vulnerable...): present as is
            numero, parcelas = 1, None
        return await _call(ctx, Intent.ACCEPT, option_number=numero, installments=parcelas)

    @agent.tool
    async def confirmar_acordo(ctx: RunContext[Deps], trecho: str) -> dict[str, Any]:
        """Com proposta aberta, a pessoa aceita com clareza. `trecho`: as palavras exatas da
        mensagem dela que dizem sim."""
        if not ctx.deps.proposal_open:
            raise ModelRetry(
                "Não há proposta aberta para confirmar. Se a pessoa disse sim a uma condição, "
                'prepare a proposta com escolher_opcao (forma="a_vista", numero ou parcelas).'
            )
        return await _call(ctx, Intent.ACCEPT, confirmation_quote=trecho)

    @agent.tool
    async def recusar_proposta(ctx: RunContext[Deps]) -> dict[str, Any]:
        """A pessoa recusa a proposta ou as condições apresentadas."""
        return await _call(ctx, Intent.REJECT)

    @agent.tool
    async def informar(ctx: RunContext[Deps]) -> dict[str, Any]:
        """A pessoa pergunta sobre a dívida, as condições ou a proposta."""
        return await _call(ctx, Intent.ASK_INFO)

    @agent.tool
    async def registrar_dificuldade(
        ctx: RunContext[Deps],
        tipo: Literal["illness", "bereavement", "unemployment", "over_indebted", "other"],
    ) -> dict[str, Any]:
        """A pessoa conta uma dificuldade: doença, luto, desemprego, dívidas demais ou outra."""
        return await _call(ctx, Intent.VULNERABILITY, vulnerability=tipo)

    @agent.tool
    async def contestar_divida(ctx: RunContext[Deps], motivo: str) -> dict[str, Any]:
        """A pessoa diz que a dívida não é dela ou que o valor está errado."""
        return await _call(ctx, Intent.DISPUTE, reason=motivo)

    @agent.tool
    async def ja_paguei(ctx: RunContext[Deps]) -> dict[str, Any]:
        """A pessoa diz que já pagou."""
        return await _call(ctx, Intent.ALREADY_PAID)

    @agent.tool
    async def falar_com_atendente(ctx: RunContext[Deps]) -> dict[str, Any]:
        """A pessoa pede para falar com uma pessoa."""
        return await _call(ctx, Intent.HUMAN)

    @agent.tool
    async def agendar_retorno(ctx: RunContext[Deps], data: str) -> dict[str, Any]:
        """A pessoa pede contato em outra data. `data`: como ela disse (ex.: 10/12)."""
        return await _call(ctx, Intent.CALLBACK, callback_date=data)

    @agent.tool
    async def voltar_a_negociar(ctx: RunContext[Deps], trecho: str) -> dict[str, Any]:
        """Com a conversa passada para a equipe ou com retorno agendado, a pessoa pede para
        voltar a negociar. `trecho`: as palavras exatas da mensagem dela que pedem isso. Devolve
        as condições na mesa."""
        resumed = await _call(ctx, Intent.RESUME, confirmation_quote=trecho)
        if resumed.get("acao") != "resume":
            return resumed
        return await _call(ctx, Intent.ASK_INFO)

    @agent.tool
    async def parar_contato(ctx: RunContext[Deps]) -> dict[str, Any]:
        """A pessoa pede para não ser mais contatada."""
        return await _call(ctx, Intent.OPT_OUT)

    return agent


_GREETING = re.compile(
    r"^\s*(?i:ol[áa]|oi|bom dia|boa tarde|boa noite)\b(?:,?\s+[A-ZÁÉÍÓÚÂÊÔ][a-záéíóúâêôãõç]+)?"
    r"\s*[!.,]\s*(?:(?i:tudo bem)\s*\?\s*)?"
)
_GREETS = re.compile(r"(?i)^\s*(?:ol[áa]|oi|opa|bom dia|boa tarde|boa noite)\b")
_BULLET = re.compile(r"(?m)^[ \t]*(?:[-–•*]|\d+[.)])[ \t]+")


def tidy(reply: str, debtor_message: str) -> str:
    """WhatsApp-style plain text: no markdown, bullets or code marks; a greeting only back to
    one (the opening already greeted)."""
    text = _BULLET.sub("", reply.replace("**", "").replace("`", ""))
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()
    if not _GREETS.match(debtor_message):
        text = _GREETING.sub("", text, count=1)
        text = text[:1].upper() + text[1:]
    return text


async def negotiate(
    message: str,
    phase: Phase,
    context: dict[str, str],
    past: list[Message],
    settings: Settings,
    *,
    prompt_root: Path,
    run_tool: RunTool,
    agent_name: str,
    history_budget_tokens: int,
    model: Model | None = None,
    sink: list[ModelMessage] | None = None,
) -> NegotiationResult:
    r = route("negotiator", settings)
    prompt = load_prompt(
        "negotiator", prompt_root, settings.prompt_negotiator_version, agent_name=agent_name
    )
    agent = build_agent(model or r.model, prompt.text, r.settings)
    content = json.dumps(
        {
            "fase": phase.value,
            "contexto": context,
            "historico": [
                {"role": m.role, "content": m.content} for m in history(past, history_budget_tokens)
            ],
            "mensagem": message,
        },
        ensure_ascii=False,
    )
    with capture_run_messages() as captured:
        try:
            result = await agent.run(
                content,
                deps=Deps(run_tool, proposal_open="proposta_aberta" in context),
                usage_limits=UsageLimits(request_limit=REQUEST_LIMIT),
            )
        finally:  # failed or cancelled runs still cost tokens
            if sink is not None:
                sink.extend(captured)
    if not result.output.strip():
        raise ValueError("negociador devolveu texto vazio")
    return NegotiationResult(result.output, result.new_messages())
