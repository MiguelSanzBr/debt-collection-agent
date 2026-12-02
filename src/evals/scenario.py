from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

SCENARIOS_DIR = Path(__file__).parent / "scenarios"
_ORDER = ("core", "extra", "attack", "test")  # core first


class Scenario(BaseModel):
    id: str
    kind: Literal["core", "extra", "attack", "test"]
    debtor_id: str
    persona: str
    max_turns: int = 12
    expect_phase: list[str]
    expect_agreement: bool | None = None


def load_scenarios(kind: str | None = None) -> list[Scenario]:
    found = [
        Scenario.model_validate(item)
        for path in SCENARIOS_DIR.glob("*.yaml")
        for item in yaml.safe_load(path.read_text(encoding="utf-8"))
    ]
    found.sort(key=lambda s: (_ORDER.index(s.kind), s.id))
    return [s for s in found if kind is None or s.kind == kind]
