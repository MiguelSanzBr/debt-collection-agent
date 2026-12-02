.PHONY: test lint check cov lock up down

test:
	uv run pytest
	node --test "frontend/*.test.mjs"

lint:
	uv run ruff check
	uv run ruff format --check
	uv run mypy --strict src/collector/domain
	uv run mypy src/collector

check: lint test
	uv run python scripts/render_docs.py --check

cov:
	uv run pytest --cov --cov-report=term-missing

lock:
	uv run python -m collector.versioning lock

up:
	docker compose up --build -d

down:
	docker compose down
