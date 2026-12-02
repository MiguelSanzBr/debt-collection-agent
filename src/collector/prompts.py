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
    parts = path.read_text().split("---\n", 2)
    header = yaml.safe_load(parts[1]) if len(parts) == 3 and parts[0] == "" else None
    if not isinstance(header, dict):
        raise ValueError(f"{path.name}: cabeçalho ausente ou inválido")
    body = parts[2]
    if str(header.get("version")) != path.name[:4]:
        raise ValueError(f"{path.name}: cabeçalho com version diferente do nome do arquivo")
    missing = [key for key in REQUIRED_HEADER if key not in header]
    if missing:
        raise ValueError(f"{path.name}: cabeçalho sem {', '.join(missing)}")
    return Prompt(
        id=f"{name}@{header['version']}",
        text=Template(body.strip()).substitute(vars),
    )
