from pathlib import Path

import pytest

from collector.versioning import check_lock, compute_lock, main, resolve, write_lock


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


def test_resolve_accepts_yaml_and_bare_number(tmp_path: Path) -> None:
    _touch(tmp_path / "0001.yaml")
    _touch(tmp_path / "0002_b.md")
    _touch(tmp_path / "notas.md")
    _touch(tmp_path / "0003_x.txt")
    assert resolve(tmp_path, "0001").name == "0001.yaml"
    assert resolve(tmp_path).name == "0002_b.md"


def test_pinned_must_be_four_digits(tmp_path: Path) -> None:
    _touch(tmp_path / "0001_a.md")
    for bad in ("1", "00*", "000a"):
        with pytest.raises(ValueError):
            resolve(tmp_path, bad)


def test_compute_lock_only_md_and_yaml_and_missing_root(tmp_path: Path) -> None:
    root = tmp_path / "prompts"
    _touch(root / "a" / "0001.yaml")
    _touch(root / "a" / "0001_a.md")
    _touch(root / "a" / "lixo.pyc")
    assert sorted(compute_lock([root])) == ["prompts/a/0001.yaml", "prompts/a/0001_a.md"]
    assert compute_lock([tmp_path / "nope"]) == {}


def test_main_lock_and_check_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    first = _touch(tmp_path / "prompts" / "a" / "0001_a.md", "v1")
    assert main(["check"]) == 2
    assert "versions.lock" in capsys.readouterr().err
    assert main(["lock"]) == 0
    assert main(["check"]) == 0
    first.write_text("editado")
    assert main(["check"]) == 1
    assert main(["outro"]) == 2


def test_check_corrupt_lock_exits_2(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "versions.lock").write_text("{nao é json")
    assert main(["check"]) == 2
    assert "versions.lock" in capsys.readouterr().err
