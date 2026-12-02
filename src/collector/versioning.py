import hashlib
import json
import sys
from pathlib import Path

ROOTS = [Path("prompts"), Path("policies")]
LOCK = Path("versions.lock")


def resolve(directory: Path, pinned: str | None = None) -> Path:
    pattern = f"{pinned}_*" if pinned else "[0-9][0-9][0-9][0-9]_*"
    found = sorted(directory.glob(pattern)) if directory.is_dir() else []
    if not found:
        raise FileNotFoundError(f"{directory}: versão {pinned or 'alguma'} não existe")
    return found[-1]


def compute_lock(roots: list[Path]) -> dict[str, str]:
    # a chave é relativa ao pai da raiz; arquivos do repositório começam em prompts/ ou policies/
    return {
        path.relative_to(root.parent).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for root in roots
        if root.is_dir()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def write_lock(roots: list[Path], lock: Path) -> None:
    lock.write_text(json.dumps(compute_lock(roots), indent=2, sort_keys=True) + "\n")


def check_lock(roots: list[Path], lock: Path) -> list[str]:
    published: dict[str, str] = json.loads(lock.read_text())
    current = compute_lock(roots)
    return sorted(name for name, digest in published.items() if current.get(name) != digest)


def main(argv: list[str]) -> int:
    if argv == ["lock"]:
        write_lock(ROOTS, LOCK)
        return 0
    if argv == ["check"]:
        bad = check_lock(ROOTS, LOCK)
        for name in bad:
            print(f"publicado foi alterado ou removido: {name}", file=sys.stderr)
        return 1 if bad else 0
    print("uso: python -m collector.versioning lock|check", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
