from dataclasses import dataclass
from pathlib import Path
from string import Template

import yaml

from collector.versioning import resolve

REQUIRED_HEADER = ("version", "previous", "created_at", "reason")


@dataclass(frozen=True)
class Prompt:
    id: str
    text: str


def load_prompt(name: str, root: Path, pinned: str | None = None, **vars: str) -> Prompt:
    path = resolve(root / name, pinned)
    _, header_text, body = path.read_text().split("---\n", 2)
    header = yaml.safe_load(header_text) or {}
    missing = [key for key in REQUIRED_HEADER if key not in header]
    if missing:
        raise ValueError(f"{path.name}: cabeçalho sem {', '.join(missing)}")
    return Prompt(
        id=f"{name}@{header['version']}",
        text=Template(body.strip()).substitute(vars),
    )
