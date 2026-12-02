.PHONY: test lint check cov

test:
	uv run pytest

lint:
	uv run ruff check
	uv run ruff format --check
	uv run mypy --strict src/collector/domain
	uv run mypy src/collector

check: lint test

cov:
	uv run pytest --cov --cov-report=term-missing
