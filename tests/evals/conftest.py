import pytest


@pytest.fixture(autouse=True)
def pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    # the eval tests script the interpreter and the writer: the pipeline flow
    monkeypatch.setenv("NEGOTIATION_MODE", "pipeline")
