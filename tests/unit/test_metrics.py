import httpx

from collector.api import create_app
from tests.unit.test_turn import IDENTITY, interpreter, make, opened, settings, writer  # noqa: F401


async def scrape() -> str:
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/metrics")
    assert r.status_code == 200
    return r.text


def value(text: str, prefix: str) -> float:
    lines = [x for x in text.splitlines() if x.startswith(prefix)]
    return sum(float(x.rsplit(" ", 1)[1]) for x in lines)


async def test_metrics_exposes_turn_latency_histogram(settings):  # noqa: F811
    before = await scrape()
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, _ = await make(settings, models)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 e 012")
    text = await scrape()
    count = "collector_turn_latency_seconds_count"
    assert value(text, count) == value(before, count) + 1
    assert 'collector_turn_latency_seconds_bucket{le="0.5"}' in text
    assert 'action="present_offer"' in text
    for name in ("collector_llm_tokens_total{", "collector_llm_cost_usd_total{"):
        assert value(text, name) > value(before, name)


async def test_metrics_labels_have_no_ids(settings):  # noqa: F811
    models = {"interpreter": interpreter(IDENTITY), "writer": writer()}
    service, _ = await make(settings, models)
    cid = await opened(service)
    await service.handle(cid, "12/03/1985 e 012")
    text = await scrape()
    assert cid not in text
    assert '"d1"' not in text
    assert "12/03/1985" not in text
