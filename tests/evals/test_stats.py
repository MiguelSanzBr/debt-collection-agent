import pytest

from evals.stats import wilson


def test_wilson_known_values():
    low, high = wilson(0, 33)
    assert low == pytest.approx(0.0, abs=1e-9)
    assert high == pytest.approx(0.104, abs=1e-3)
    assert wilson(0, 0) == (0.0, 1.0)
    low, high = wilson(33, 33)
    assert high == pytest.approx(1.0) and low == pytest.approx(0.896, abs=1e-3)
