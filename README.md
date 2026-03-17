# MemoryWeave — Stage 1: Core Storage + Pipeline

Long-term memory service for LLM agents.

## What's in Stage 1

- Full ingestion pipeline: entropy filter → LLM extraction → contradiction detection → tagging → embed → store
- Hybrid retrieval: dense + sparse BM25 (Qdrant server-side RRF) → temporal decay → cross-encoder reranking → MMR diversity
- Hierarchical tag system with in-process cache and Postgres NOTIFY invalidation
- Postgres job queue (SKIP LOCKED, no Redis)
- Memory pinning (bypasses temporal decay)
- Minimal FastAPI for testing all features
- Unit + integration tests

**Stage 2** adds the MCP server (14 tools — core complete).
**Stage 3** will add the full management UI with graph view.  
**Stage 4** will add the Helm chart and production hardening.

---

## Quick Start

### 1. Copy and configure environment

```bash
cp .env.example .env
# Edit .env — at minimum set your LLM model and embedding model
```

### 2. Start backing services

**With local Ollama (recommended for homelab):**
```bash
# Start Postgres + Qdrant + Ollama
# Models are pulled automatically on first start via the ollama-init container.
docker compose --profile db --profile llm up -d
```

**Without Ollama (using a cloud LLM):**
```bash
# Set in .env:
# MEMORYWEAVE_PIPELINE_LLM__MODEL=openai/gpt-4o-mini
# MEMORYWEAVE_PIPELINE_LLM__API_BASE=   (leave blank for cloud)
# OPENAI_API_KEY=sk-...

docker compose up -d postgres qdrant
```

### 3. Run MemoryWeave

**With Docker:**
```bash
docker compose up memoryweave
```

**Locally (for development):**
```bash
pip install uv
uv sync
uv run uvicorn memoryweave.main:app --reload --reload-exclude "logs/*" --reload-exclude "scripts/*" --host 0.0.0.0 --port 8005
```

---

## API

Interactive docs at http://localhost:8005/docs

### Ingest a memory

```bash
curl -X POST http://localhost:8005/api/v1/ingest/turn \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": "john",
    "session_id": "session-001",
    "turn_index": 0,
    "role": "user",
    "content": "I really enjoy hiking and rock climbing on weekends"
  }'
```

Response:
```json
{"job_id": "...", "status": "queued", "skipped": false}
```

### Check job status

```bash
curl http://localhost:8005/api/v1/ingest/job/{job_id}
```

### Retrieve memories

```bash
curl -X POST http://localhost:8005/api/v1/retrieve \
  -H "Content-Type: application/json" \
  -d '{
    "user_id": "john",
    "query": "What outdoor activities does this person enjoy?",
    "top_k": 5
  }'
```

### List memories

```bash
curl "http://localhost:8005/api/v1/memories?user_id=john&status=valid&sort=importance"
```

### Pin a memory (always retrieved regardless of age)

```bash
curl -X PATCH http://localhost:8005/api/v1/memories/{memory_id} \
  -H "Content-Type: application/json" \
  -d '{"pinned": true}'
```

### List tags (MCP)

`memory_list_tags` returns the full tag hierarchy with memory counts. Available as an MCP tool and via the REST endpoint:

```bash
curl http://localhost:8005/api/v1/tags
```

### Create a tag

```bash
curl -X POST http://localhost:8005/api/v1/tags \
  -H "Content-Type: application/json" \
  -d '{"path": "person.preferences.music", "description": "Music preferences and genres"}'
```

### Merge two tags

```bash
curl -X POST http://localhost:8005/api/v1/tags/person.preferences.hiking/merge \
  -H "Content-Type: application/json" \
  -d '{"merge_into": "person.preferences.outdoor-activities"}'
```

### User stats

```bash
curl http://localhost:8005/api/v1/admin/stats/john
```

---

## Configuration

All settings via environment variables. See `.env.example` for the full list.

| Variable | Default | Description |
|---|---|---|
| `MEMORYWEAVE_PIPELINE_LLM__MODEL` | `ollama/mistral:7b-instruct` | LiteLLM model string for pipeline |
| `MEMORYWEAVE_PIPELINE_LLM__API_BASE` | `http://localhost:11434` | API base URL (Ollama default) |
| `MEMORYWEAVE_EMBEDDING__MODEL` | `nomic-embed-text` | Embedding model name |
| `MEMORYWEAVE_EMBEDDING__BASE_URL` | `http://localhost:11434/v1` | Embedding API base |
| `MEMORYWEAVE_EMBEDDING__DIMENSION` | `768` | Vector dimension (must match model) |
| `MEMORYWEAVE_RETRIEVAL__MMR_ENABLED` | `true` | Enable MMR diversity reranking |
| `MEMORYWEAVE_RETRIEVAL__MMR_LAMBDA` | `0.7` | MMR lambda (0=diversity, 1=relevance) |
| `MEMORYWEAVE_INGESTION__ENTROPY_THRESHOLD` | `0.35` | Min score for extraction |
| `MEMORYWEAVE_RETRIEVAL__SYSTEM_CONTEXT_BOOST` | `1.2` | Score multiplier for memories matching `system_context` tag |
| `MEMORYWEAVE_CONSOLIDATION__CRON` | `0 3 * * *` | Nightly consolidation schedule; `"disabled"` to use external scheduler |
| `MEMORYWEAVE_CONSOLIDATION__STALE_SESSION_HOURS` | `24` | Hours before SESSION-scoped memories are expired |
| `MEMORYWEAVE_CONSOLIDATION__MAX_ACTIVE_QUESTIONS` | `10` | Max pending clarification questions per user |
| `MEMORYWEAVE_CONSOLIDATION__QUESTION_STALE_DAYS` | `7` | Days before presented NORMAL/LOW questions are auto-dismissed |
| `MEMORYWEAVE_CONSOLIDATION__MAX_QUESTION_LENGTH` | `500` | Max character length of a generated question |
| `MEMORYWEAVE_AUTH__MODE` | `none` | `none`, `api_key`, or `proxy`. In docker-compose, defaults to `api_key`. |
| `MEMORYWEAVE_AUTH__API_KEYS` | `` | Comma-separated master API keys (required when `mode=api_key`). |

### LiteLLM model string examples

```bash
# Local (Ollama)
MEMORYWEAVE_PIPELINE_LLM__MODEL=ollama/mistral:7b-instruct
MEMORYWEAVE_PIPELINE_LLM__MODEL=ollama/mistral:7b-instruct-q4  # quantized, less RAM

# OpenAI
MEMORYWEAVE_PIPELINE_LLM__MODEL=openai/gpt-4o-mini
MEMORYWEAVE_PIPELINE_LLM__API_BASE=   # leave blank

# Anthropic
MEMORYWEAVE_PIPELINE_LLM__MODEL=anthropic/claude-haiku-4-5

# Groq (fast, free tier)
MEMORYWEAVE_PIPELINE_LLM__MODEL=groq/llama-3.1-8b-instant

# OpenRouter
MEMORYWEAVE_PIPELINE_LLM__MODEL=openrouter/meta-llama/llama-3.1-8b-instruct
```

---

## Running Tests

```bash
# Unit tests only (no external services needed)
uv run pytest tests/unit/ -v

# Integration tests (requires running Postgres + Qdrant + embedding model)
docker compose up -d postgres qdrant
INTEGRATION_TESTS=1 uv run pytest tests/integration/ -v
```

---

## Architecture

```
Request
  │
  ▼
FastAPI (main.py)
  │
  ├─ /api/v1/ingest/turn  ──► IngestionService.enqueue_turn()
  │                               │
  │                               ├─ Log to episodic_log (Postgres)
  │                               ├─ entropy_score() — no LLM
  │                               └─ Enqueue to ingestion_jobs (Postgres SKIP LOCKED)
  │
  │                            [Background Worker]
  │                               │
  │                               ├─ Stage 2: LLM extraction (LiteLLM)
  │                               ├─ Stage 3: Contradiction detection (LLM + Qdrant)
  │                               ├─ Stage 4: Tag assignment (LLM + tag cache)
  │                               └─ Stage 5: Embed + store (Qdrant + Postgres)
  │
  └─ /api/v1/retrieve     ──► RetrievalService.retrieve()
                                  │
                                  ├─ Embed query
                                  ├─ Qdrant hybrid search (dense + BM25, server-side RRF)
                                  ├─ Temporal decay scoring
                                  ├─ Cross-encoder reranking
                                  └─ MMR diversity selection
```

---

## Project Structure

```
memoryweave/
├── src/memoryweave/
│   ├── main.py              FastAPI app
│   ├── config.py            All settings (env-var driven)
│   ├── models.py            Pydantic data models
│   ├── mcp/
│   │   └── server.py        MCP server (14 tools, FastMCP)
│   ├── llm/
│   │   └── pipeline.py      LiteLLM wrapper for pipeline LLM
│   ├── processing/
│   │   ├── embedding.py     Embedding providers
│   │   ├── sparse.py        BM25 + entropy scoring
│   │   ├── reranker.py      Cross-encoder + MMR
│   │   └── prompts.py       All LLM prompt templates
│   ├── storage/
│   │   ├── postgres.py      Postgres: memories, tags, jobs, locks
│   │   ├── qdrant.py        Qdrant: vectors, hybrid search
│   │   └── tag_cache.py     In-process TTL cache
│   ├── services/
│   │   ├── ingestion.py     5-stage ingestion pipeline
│   │   └── retrieval.py     Retrieval + scoring
│   └── jobs/
│       └── worker.py        Background SKIP LOCKED worker
├── migrations/              Alembic schema
├── tests/
│   ├── unit/                No external services
│   └── integration/         Requires running stack
├── deploy/
│   └── postgres-init/       Extension init scripts
├── docker-compose.yml
├── Dockerfile
├── .env.example
└── pyproject.toml
```
