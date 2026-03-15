# MemoryWeave TODO

Current status: **Stage 1 complete (~75% overall)**. Core REST API, retrieval pipeline, storage, job queue, LLM ingestion pipeline, and tag consolidation are production-ready. Remaining work is the MCP server, UI, and ops hardening.

---

## Stage 1 — Finish LLM Ingestion Pipeline (HIGH PRIORITY)

The 5-stage ingestion pipeline has its structure in place (`src/memoryweave/services/ingestion.py`) but stages 2–4 are stubbed.

- [x] **Extraction** (`_run_pipeline` in `ingestion.py`) — wire `prompts.py` extraction prompt through `llm/pipeline.py` → parse `MemoryRecord` fields from response
- [x] **Contradiction detection** — retrieve top-5 semantically similar memories, call contradiction prompt, set `superseded_by` on conflicting records
- [x] **Tag assignment** — call tagging prompt, resolve tags against tag tree (create new tags if needed), persist to `memory_tags` table
- [x] **End-to-end integration test** — `tests/integration/test_pipeline.py::test_full_pipeline_stores_memory` passes with stub LLM; run with `INTEGRATION_TESTS=1 pytest tests/integration/`
- [x] **Tag consolidation endpoint** — `POST /api/v1/admin/consolidate` implemented in `src/memoryweave/services/consolidation.py`; runs merge/split/prune via LLM

---

## Stage 2 — MCP Server

File `src/memoryweave/mcp/server.py` does not exist yet.

- [ ] Create `src/memoryweave/mcp/` package
- [ ] Implement MCP server with these 8 tools (per DESIGN §9b):
  - [ ] `remember_turn` — ingest a conversation turn
  - [ ] `search_memories` — hybrid retrieval with filters
  - [ ] `get_memory` — fetch single memory by ID
  - [ ] `update_memory` — edit content/metadata
  - [ ] `delete_memory` — soft delete
  - [ ] `list_tags` — return tag tree
  - [ ] `pin_memory` / `unpin_memory` — toggle pinned flag
- [ ] Wire MCP server into `main.py` lifespan alongside FastAPI
- [ ] Add MCP integration tests

---

## Stage 3 — UI

Directory `ui/` does not exist yet.

- [ ] Memory browser (list, search, filter by tag/date)
- [ ] Tag editor (tree view, merge, rename)
- [ ] Graph view (memory relationship visualization)
- [ ] Connect to REST API

---

## Stage 4 — Ops & Hardening

- [ ] **Prometheus metrics** — add `/metrics` endpoint; instrument ingestion latency, retrieval latency, job queue depth
- [ ] **Consolidation CronJob** — nightly job: merge near-duplicate tags, split overloaded tags, generate reflection memories
- [ ] **Reflection generation** — synthesize higher-level memories from episodic clusters (DESIGN §5 Stage 4)
- [ ] **Helm chart** — `deploy/helm/` directory; values for Postgres, Qdrant, replicas, resource limits
- [ ] **Kubernetes manifests** — update `deploy/` for production deployment

---

## Nice-to-haves / Debt

- [ ] **Embedding caching** — `processing/embedding.py` loads model but doesn't batch-optimize; add LRU cache for repeated embeddings
- [ ] **NER-based entropy** — current entropy scoring is heuristic-only (`processing/sparse.py`); DESIGN mentions NER for named entities
- [ ] **Expand unit test coverage** — ingestion pipeline stages have no unit tests yet; add with `tests/fixtures/stub_llm.py`
- [ ] **Structured logging** — add request IDs and trace context to log lines

---

## Key Files Reference

| Area | File |
|------|------|
| FastAPI app & routes | [src/memoryweave/main.py](src/memoryweave/main.py) |
| Pydantic models | [src/memoryweave/models.py](src/memoryweave/models.py) |
| Ingestion pipeline (stubs here) | [src/memoryweave/services/ingestion.py](src/memoryweave/services/ingestion.py) |
| Retrieval pipeline | [src/memoryweave/services/retrieval.py](src/memoryweave/services/retrieval.py) |
| LLM wrapper (LiteLLM) | [src/memoryweave/llm/pipeline.py](src/memoryweave/llm/pipeline.py) |
| Prompt templates | [src/memoryweave/processing/prompts.py](src/memoryweave/processing/prompts.py) |
| BM25 + entropy scoring | [src/memoryweave/processing/sparse.py](src/memoryweave/processing/sparse.py) |
| Cross-encoder + MMR | [src/memoryweave/processing/reranker.py](src/memoryweave/processing/reranker.py) |
| PostgreSQL storage | [src/memoryweave/storage/postgres.py](src/memoryweave/storage/postgres.py) |
| Qdrant storage | [src/memoryweave/storage/qdrant.py](src/memoryweave/storage/qdrant.py) |
| Tag cache | [src/memoryweave/storage/tag_cache.py](src/memoryweave/storage/tag_cache.py) |
| Background worker | [src/memoryweave/jobs/worker.py](src/memoryweave/jobs/worker.py) |
| Design spec | [ai/DESIGN.md](ai/DESIGN.md) |
| Integration tests | [tests/integration/test_pipeline.py](tests/integration/test_pipeline.py) |
| Stub LLM fixture | [tests/fixtures/stub_llm.py](tests/fixtures/stub_llm.py) |
