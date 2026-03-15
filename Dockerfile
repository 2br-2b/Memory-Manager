# ── Stage 1: Python dependencies ─────────────────────────────
FROM python:3.13-slim AS python-deps

# Pass --build-arg TORCH_BACKEND=cu124 (or cu121, etc.) for GPU prod builds.
# Defaults to cpu for local/dev builds.
ARG TORCH_BACKEND=cpu
ENV HF_HOME=/app/.cache/huggingface

RUN --mount=type=cache,target=/var/cache/apt,sharing=locked \
    --mount=type=cache,target=/var/lib/apt,sharing=locked \
    apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl

COPY --from=ghcr.io/astral-sh/uv:0.6.6 /uv /usr/local/bin/uv

WORKDIR /app

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"

COPY pyproject.toml uv.lock* ./

# Install dependencies using the system Python (no managed Python download).
# UV_TORCH_BACKEND selects the right torch wheel (cpu ~180 MB, cu124 ~2 GB).
# --mount=type=cache keeps downloaded wheels on the host between builds (never stored in image).
RUN --mount=type=cache,target=/root/.cache/uv \
    UV_LINK_MODE=copy UV_TORCH_BACKEND=${TORCH_BACKEND} uv sync --frozen --no-dev --python /usr/local/bin/python3 \
    || UV_LINK_MODE=copy UV_TORCH_BACKEND=${TORCH_BACKEND} uv sync --no-dev --python /usr/local/bin/python3

# Bake cross-encoder into the image (~80MB) — avoids cold-start latency
RUN uv run --python /usr/local/bin/python3 python -c "from sentence_transformers import CrossEncoder; CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2'); print('Cross-encoder cached')"

# ── Stage 2: Runtime ──────────────────────────────────────────
FROM python:3.13-slim AS runtime

WORKDIR /app

RUN useradd -m -u 1000 memoryweave

# Copy venv and cached models from build stage
COPY --chown=memoryweave --from=python-deps /app/.venv ./.venv
COPY --chown=memoryweave --from=python-deps /app/.cache/huggingface /app/.cache/huggingface

# Copy application source
COPY --chown=memoryweave src/ ./src/
COPY --chown=memoryweave migrations/ ./migrations/
COPY --chown=memoryweave alembic.ini ./

USER memoryweave

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"
ENV HF_HOME=/app/.cache/huggingface

# Production: 1 worker (background tasks run inside the single process)
# For dev with live reload, use: uvicorn memoryweave.main:app --reload --workers 1
CMD ["uvicorn", "memoryweave.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "1", \
     "--loop", "uvloop"]
