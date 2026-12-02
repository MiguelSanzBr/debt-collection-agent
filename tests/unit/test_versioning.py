from pathlib import Path

import pytest

from collector.versioning import check_lock, compute_lock, resolve, write_lock


def _touch(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_resolve_picks_highest(tmp_path: Path) -> None:
    _touch(tmp_path / "0001_a.md")
    _touch(tmp_path / "0002_b.md")
    assert resolve(tmp_path).name == "0002_b.md"


def test_resolve_pinned(tmp_path: Path) -> None:
    _touch(tmp_path / "0001_a.md")
    _touch(tmp_path / "0002_b.md")
    assert resolve(tmp_path, "0001").name == "0001_a.md"
    with pytest.raises(FileNotFoundError):
        resolve(tmp_path, "0009")
    with pytest.raises(FileNotFoundError):
        resolve(tmp_path / "missing")


def test_check_lock_flags_edited_published_file(tmp_path: Path) -> None:
    root = tmp_path / "prompts"
    first = _touch(root / "opening" / "0001_a.md", "v1")
    lock = tmp_path / "versions.lock"
    write_lock([root, tmp_path / "policies"], lock)
    assert check_lock([root], lock) == []
    first.write_text("editado")
    assert check_lock([root], lock) == ["prompts/opening/0001_a.md"]
    first.unlink()
    assert check_lock([root], lock) == ["prompts/opening/0001_a.md"]


def test_new_version_is_not_a_violation(tmp_path: Path) -> None:
    root = tmp_path / "prompts"
    _touch(root / "opening" / "0001_a.md")
    lock = tmp_path / "versions.lock"
    write_lock([root], lock)
    _touch(root / "opening" / "0002_b.md")
    assert check_lock([root], lock) == []
    assert "prompts/opening/0002_b.md" in compute_lock([root])
