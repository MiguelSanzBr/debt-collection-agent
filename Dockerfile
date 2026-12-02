FROM python:3.13-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PATH="/app/.venv/bin:$PATH"
WORKDIR /app
RUN useradd --create-home app
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY alembic.ini targets.yaml versions.lock ./
COPY alembic ./alembic
COPY policies ./policies
COPY prompts ./prompts
COPY frontend ./frontend
RUN uv sync --frozen --no-dev && chown -R app /app
USER app
EXPOSE 8000
CMD ["collector", "serve", "--host", "0.0.0.0"]
