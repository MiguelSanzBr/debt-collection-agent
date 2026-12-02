from collections import defaultdict
from datetime import datetime
from typing import Any, Literal

import structlog
from pydantic_ai.messages import ModelMessage, ModelResponse

from collector.domain.engine import Action
from collector.domain.models import UsageRow
from collector.domain.ports import Store
from collector.observability.cost import cost_micro_usd

log = structlog.get_logger(__name__)


def _bare(spec: str) -> str:
    return spec.rpartition(":")[2]


def usage_rows(
    messages: list[ModelMessage],
    *,
    trace_id: str,
    conversation_id: str,
    turn: int,
    component: str,
    model_spec: str,
    prompt_id: str,
    policy_version: str,
    now: datetime,
    model_specs: list[str] | None = None,
) -> list[UsageRow]:
    by_name = {_bare(s): s for s in model_specs or []}
    fallback = model_specs[-1] if model_specs else model_spec
    out = []
    for m in messages:
        if not isinstance(m, ModelResponse):
            continue
        spec = by_name.get(_bare(m.model_name or ""))
        if spec is None:
            # shortcut: a server-side fallback substitute is priced as the requested spec; price
            # by m.model_name once substitutes show up in the ledger
            spec = fallback
            if model_specs and spec != "demo":  # demo is a local FunctionModel, nothing to map
                log.warning("usage_model_unmapped", model_name=m.model_name, fallback=spec)
        u = m.usage
        counters = {
            "input_tokens": u.input_tokens,
            "output_tokens": u.output_tokens,
            "cache_read_tokens": u.cache_read_tokens,
            "cache_write_tokens": u.cache_write_tokens,
        }
        out.append(
            UsageRow(
                trace_id, conversation_id, turn, component, spec, prompt_id, policy_version,
                **counters, cost_micro_usd=cost_micro_usd(spec, counters), created_at=now,
            )
        )  # fmt: skip
    return out


def usd(micro: int) -> str:
    return f"{micro // 1_000_000}.{micro % 1_000_000:06d}"


async def _rows_by_outcome(store: Store) -> dict[str, list[UsageRow]]:
    groups: dict[str, list[UsageRow]] = defaultdict(list)
    conversations: dict[str, str] = {}
    for row in await store.list_usage():
        cid = row.conversation_id
        if cid not in conversations:
            conv = await store.get_conversation(cid)
            conversations[cid] = (conv.outcome if conv else None) or "open"
        groups[conversations[cid]].append(row)
    return groups


async def costs(
    store: Store, group_by: Literal["model", "prompt", "conversation", "outcome"]
) -> list[dict[str, Any]]:
    if group_by == "outcome":
        groups = await _rows_by_outcome(store)
    else:
        attr = {"model": "model_spec", "prompt": "prompt_id", "conversation": "conversation_id"}
        groups = defaultdict(list)
        for row in await store.list_usage():
            groups[getattr(row, attr[group_by])].append(row)
    return [
        {
            "key": key,
            "calls": len(rs),
            "input_tokens": sum(r.input_tokens for r in rs),
            "output_tokens": sum(r.output_tokens for r in rs),
            "cost_usd": usd(sum(r.cost_micro_usd for r in rs)),
        }
        for key, rs in sorted(groups.items())
    ]


async def cost_per_agreement(store: Store) -> str:
    agreements = await store.list_conversations(outcome=Action.CONFIRM.value)
    if not agreements:
        return usd(0)
    ids = {c.id for c in agreements}
    total = sum(r.cost_micro_usd for r in await store.list_usage() if r.conversation_id in ids)
    n = len(agreements)
    # média em micro-US$ inteiros, arredondada para cima na metade, sem float
    return usd((2 * total + n) // (2 * n))
