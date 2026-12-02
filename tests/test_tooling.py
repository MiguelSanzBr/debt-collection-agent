from pydantic_ai import models


def test_model_requests_blocked_in_tests() -> None:
    assert models.ALLOW_MODEL_REQUESTS is False
