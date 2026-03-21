# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Documentation Maintenance

Keep the following files in sync with any code or design changes:

- **`README.md`** — update defaults table if config defaults change; update architecture diagram or API examples if endpoints or behaviour change.
- **`ai/DESIGN.md`** — update the affected section whenever data models (`models.py`), storage schema (`migrations/`), service logic, or stage status changes.
- **`ai/TODO.md`** — mark items complete when implemented; add new items when scope expands.
- **`CLAUDE.md`** — update commands, module map, or architecture notes when the project structure or tooling changes.

The `ai/RESEARCH.md` and `ai/GLOSSARY.md` files are reference documents and do not need updating unless new design decisions are made that contradict or extend them.

## Commands

```bash
# Install dependencies
uv sync

# Run the service locally (dev)
uv run uvicorn persistag.main:app --reload --reload-exclude "logs/*" --reload-exclude "scripts/*" --host 0.0.0.0 --port 8005

# Unit tests (no external services required)
uv run pytest tests/unit/ -v

# Single test
uv run pytest tests/unit/test_mmr.py::test_mmr_selects_diverse_results -v

# Integration tests (requires running Postgres + Qdrant + embedding model)
docker compose up -d postgres qdrant
INTEGRATION_TESTS=1 uv run pytest tests/integration/ -v

# Lint
uv run ruff check src/ tests/

# Type check
uv run pyright

# Start full stack (API + UI + DB)
docker compose --profile db --profile app up -d

# Start full stack with local Ollama
docker compose --profile db --profile app --profile llm up -d

# Run database migrations only
uv run python -c "import asyncio; from persistag.migrations import run_migrations; from persistag.config import get_settings; asyncio.run(run_migrations(get_settings().storage.postgres.dsn))"

# Build the Claude Code hooks plugin (run after any change to src/apps/claude-hooks/src/)
pnpm nx run claude-hooks:build
```

## Type Checking

Pyright is configured in strict mode (`pyrightconfig.json`). Never use `type: ignore` or any type suppression. Fix the underlying type issue instead.

## Architecture

PersisTag is a long-term memory service for LLM agents. **All stages (1–5) are complete**: ingestion pipeline, hybrid retrieval, REST API, MCP server (14 tools), React UI, tag consolidation, Prometheus metrics, rate limiting, and Helm chart. Remaining work is minor ops/hardening items (see `ai/TODO.md`).

### Data Flow

**Ingestion (async):**
```
POST /api/v1/ingest/turn
  → IngestionService.enqueue_turn()
      → entropy_score() [heuristic, no LLM — filters phatic chatter below threshold 0.35]
      → write to episodic_log (Postgres)
      → enqueue to ingestion_jobs (Postgres SKIP LOCKED queue)

[Background IngestionWorker — SKIP LOCKED polling at 500ms]
  → Stage 2: LLM extraction (LiteLLM → prompts.py)
  → Stage 3: Contradiction detection (semantic search + LLM)
  → Stage 4: Tag assignment (LLM + TagCache)
  → Stage 5: Embed (EmbeddingProvider) + store (Qdrant dense+sparse, Postgres metadata)
```

**Retrieval (sync):**
```
POST /api/v1/retrieve
  → RetrievalService.retrieve()
      → embed query
      → Qdrant hybrid search (dense vector + BM25 sparse, server-side RRF fusion)
      → temporal decay scoring (pinned memories bypass decay)
      → CrossEncoderReranker
      → MMR diversity selection
```

### Key Design Decisions

- **No Redis.** Tag cache = in-process TTL dict invalidated via Postgres NOTIFY. Job queue = Postgres `SKIP LOCKED`. Dedup locks = `pg_try_advisory_lock`.
- **Bi-temporal model.** Facts are never deleted — they are *invalidated* (`t_valid_end`, `t_system_invalidated`). `superseded_by` links the chain.
- **Pipeline LLM is separate from host LLM.** Configured via LiteLLM model string (`PERSISTAG_PIPELINE_LLM__MODEL`). Supports Ollama, OpenAI, Anthropic, Groq, OpenRouter.
- **Qdrant collections are per-user.** Each `user_id` gets its own Qdrant collection, created lazily on first ingest.
- **Hybrid retrieval dominates accuracy.** Per research in `ai/RESEARCH.md`: retrieval method accounts for a 20-point accuracy swing vs. 3–8 points from write strategy. BM25-only on extracted facts has a 46% retrieval failure rate under vocabulary mismatch.
- **Tags are a controlled tree (max depth 5).** LLM creates new leaf tags at ingestion. The consolidation job (`ConsolidationService`) merges near-duplicates nightly. Tag cache is invalidated via Postgres NOTIFY on `tag_tree_updated`.

### Module Map

| Module | Responsibility |
|---|---|
| `main.py` | FastAPI app, lifespan wiring, all route handlers |
| `auth.py` | API key + proxy auth middleware; `require_own_user()` / `require_admin()` |
| `metrics.py` | Prometheus counters/histograms/gauge; imported by `main.py` and `jobs/worker.py` |
| `config.py` | All settings via env vars (pydantic-settings) |
| `models.py` | All Pydantic data models (`MemoryRecord`, `IngestTurnRequest`, etc.) |
| `services/ingestion.py` | 5-stage ingestion pipeline |
| `services/retrieval.py` | Retrieval + scoring pipeline |
| `services/consolidation.py` | Tag merge/split/prune + reflection generation |
| `llm/base.py` | `LLMProvider` Protocol (structural — satisfied by `PipelineLLMProvider` and `StubLLMProvider`) |
| `llm/pipeline.py` | LiteLLM wrapper for the pipeline LLM |
| `processing/prompts.py` | All LLM prompt templates |
| `processing/sparse.py` | BM25 sparse encoder + entropy scoring |
| `processing/embedding.py` | Embedding provider abstraction + `CachedEmbeddingProvider` (LRU) |
| `processing/reranker.py` | Cross-encoder reranker + MMR |
| `storage/postgres.py` | All Postgres operations (memories, tags, jobs, advisory locks) |
| `storage/qdrant.py` | Qdrant vector operations + hybrid search |
| `storage/tag_cache.py` | In-process TTL cache for the tag tree |
| `jobs/worker.py` | Background SKIP LOCKED ingestion worker |
| `mcp/server.py` | MCP server exposing 14 tools over stdio/SSE |
| `api/` | Shared API request/response helpers |
| `ratelimit.py` | Token-bucket rate limiting middleware (per-user, 5 ingest / 10 retrieve req/s) |
| `migrations.py` | Schema migrations runner (applied automatically at startup) |

### Design Documents

- `ai/DESIGN.md` — Full system design spec (data model, MCP tool contracts, consolidation algorithm, future stages)
- `ai/RESEARCH.md` — Research synthesis on LLM memory systems (A-MEM, SimpleMem, Mem0, key papers)
- `ai/TODO.md` — Staged task list with completion status; remaining items are NER entropy and question pings
- `ai/LOCALIZATION.md` — Crowdin i18n implementation plan (babel/gettext for backend, JSON for UI)

## UI

React + Vite + TypeScript app in `src/apps/web-ui/`, managed as an Nx workspace application. Uses Tailwind CSS, TanStack Query, React Router, and `@xyflow/react` for the graph view.

```bash
# Dev server (proxies /api, /openapi.json, /health → VITE_API_BASE)
pnpm install
pnpm nx run web-ui:dev

# Type check
pnpm nx run web-ui:lint

# Production build
pnpm nx run web-ui:build
```

`VITE_API_BASE` defaults to `http://localhost:8005`. The dev server runs on port 5173. In Docker, the `ui` service (profile `app`) sets `VITE_API_BASE=http://persistag:8005`.

### API Contracts (auto-generated TypeScript types)

`src/packages/api-types/src/index.ts` is **auto-generated** — do not edit it by hand. The FastAPI OpenAPI schema is the source of truth.

```bash
# Regenerate TypeScript types + Zod schemas from the FastAPI OpenAPI schema
node scripts/generate-api-contracts.mjs

# Check for drift without writing (used by CI)
node scripts/generate-api-contracts.mjs --check

# Override Python executable (e.g. outside a venv)
PERSISTAG_PYTHON=/path/to/python node scripts/generate-api-contracts.mjs

# Use a pre-exported OpenAPI JSON file instead of spawning Python
PERSISTAG_OPENAPI_JSON_PATH=openapi.json node scripts/generate-api-contracts.mjs
```

Run the generator after any change to `models.py`, route signatures, or `response_model=` annotations. The CI workflow (`.github/workflows/api-contracts.yml`) fails the build if generated files are out of date or typecheck fails.

The generated types are consumed by `src/packages/api-client/` (the typed HTTP client) and `src/apps/web-ui/` (the React app). There is no hand-written `src/apps/web-ui/src/types/api.ts` — it was removed; use `@persistag/api-types` instead.

## Localization (Crowdin)

Translatable strings are marked with `_()` from `persistag.i18n` and extracted via `babel` into `.pot`/`.po` files. Crowdin syncs those files via the `crowdin.yml` config at the project root. The Stage 3 UI will use separate JSON locale files.

```bash
# Add babel to dev dependencies first (one-time)
uv add --dev babel

# Extract / update the source template after adding/changing strings
uv run pybabel extract -F babel.cfg -k _ -o locales/persistag.pot src/
uv run pybabel update -i locales/persistag.pot -d locales -D persistag

# Initialize a new language
uv run pybabel init -l fr -i locales/persistag.pot -d locales -D persistag

# Compile .po → .mo (done at Docker build time; .mo files are gitignored)
uv run pybabel compile -d locales -D persistag
```

See `ai/LOCALIZATION.md` for the full plan: runtime locale selection, Crowdin `crowdin.yml`, Dockerfile changes, and `.gitignore` additions.

### Testing Approach

- **Unit tests** (`tests/unit/`) — pure logic, no external services: entropy scoring, MMR, BM25 sparse encoding, tag logic
- **Integration tests** (`tests/integration/`) — require running Postgres + Qdrant + an embedding model; gated by `INTEGRATION_TESTS=1`
- **Stub LLM** (`tests/fixtures/stub_llm.py`, `tests/fixtures/llm_responses.json`) — use for integration tests to avoid real LLM calls

**Rule: always add unit tests for new functionality.** Every new module or significant feature gets a corresponding `tests/unit/test_<module>.py`. MCP server tools → `test_mcp_tools.py`. New service methods → extend the relevant unit test file. New config classes → extend `test_config.py`. Tests must pass with `uv run pytest tests/unit/ -v` before considering a feature complete.

### Bulk Ingest Script

`scripts/ingest_turns.py` is a development helper for seeding the API with test turns:

```bash
# Edit the TURNS list in the script, then:
uv run python scripts/ingest_turns.py
```

It verifies the service is reachable, upserts the test user, then POSTs each turn to `POST /api/v1/ingest/turn` and prints the job status. Adjust `BASE_URL`, `USER_ID`, and `SESSION_ID` at the top of the file.

### Environment

All configuration is via environment variables prefixed `PERSISTAG_`. See `.env.example` for the full list. Double underscores (`__`) navigate nested settings (e.g. `PERSISTAG_PIPELINE_LLM__MODEL`).
