# ── Stage 1: Python dependencies ─────────────────────────────
FROM python:3.12-slim AS python-deps

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install uv

WORKDIR /app
COPY pyproject.toml uv.lock* ./

# Install dependencies (uv.lock used if present, otherwise resolves fresh)
RUN uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev

# Bake cross-encoder into the image (~80MB) — avoids cold-start latency
RUN uv run python -c "
from sentence_transformers import CrossEncoder
CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2')
print('Cross-encoder cached')
"

# Download spaCy model for NER (used in entropy scoring)
RUN uv run python -m spacy download en_core_web_sm

# ── Stage 2: Runtime ──────────────────────────────────────────
FROM python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy venv and cached models from build stage
COPY --from=python-deps /app/.venv ./.venv
COPY --from=python-deps /root/.cache/huggingface /root/.cache/huggingface

# Copy application source
COPY src/ ./src/
COPY migrations/ ./migrations/
COPY alembic.ini ./

RUN useradd -m -u 1000 memoryweave && chown -R memoryweave /app
USER memoryweave

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD curl -f http://localhost:8000/health || exit 1

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"

# Production: 1 worker (background tasks run inside the single process)
# For dev with live reload, use: uvicorn memoryweave.main:app --reload --workers 1
CMD ["uvicorn", "memoryweave.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "1", \
     "--loop", "uvloop"]
