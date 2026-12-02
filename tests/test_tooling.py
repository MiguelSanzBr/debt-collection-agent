from pathlib import Path

import yaml
from pydantic_ai import models


def test_model_requests_blocked_in_tests() -> None:
    assert models.ALLOW_MODEL_REQUESTS is False


def test_compose_publishes_ports_only_on_localhost() -> None:
    root = Path(__file__).resolve().parent.parent
    ports = [
        port
        for path in root.glob("docker-compose*.yml")
        for service in yaml.safe_load(path.read_text(encoding="utf-8"))["services"].values()
        for port in service.get("ports", [])
    ]
    assert ports and all(port.startswith("127.0.0.1:") for port in ports), ports
