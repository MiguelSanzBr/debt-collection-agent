import json
from pathlib import Path

from collector.versioning import check_lock, compute_lock

ROOT = Path(__file__).parents[1]


def test_repo_lock_clean():
    roots = [ROOT / "prompts", ROOT / "policies"]
    lock = ROOT / "versions.lock"
    assert check_lock(roots, lock) == []
    assert set(compute_lock(roots)) <= set(json.loads(lock.read_text()))
