# PersisTag TODO

Current status: **Stage 5 partially complete**. Core REST API, retrieval pipeline, storage, job queue, LLM ingestion pipeline, tag consolidation, MCP server (14 tools), pipeline MCP tool plugins (Stage 2c), full consolidation improvements (Stage 3), tag merge subtree rules, contradiction check during retag, question-answer detection in ingestion (Stage 4.5), auto-answer via pipeline MCP, full management UI (Stage 4), auth system (API key + proxy/authentik mode, ownership enforcement, StrEnum types), Prometheus metrics (`/metrics` endpoint with ingestion/retrieval/queue instrumentation), and embedding LRU cache (`CachedEmbeddingProvider`, `PERSISTAG_EMBEDDING__CACHE_SIZE`) are all production-ready. Remaining work is Helm chart and K8s manifests.

---

## Stage 1 — Finish LLM Ingestion Pipeline (COMPLETE)

- [x] **Extraction** — wire `prompts.py` extraction prompt through `llm/pipeline.py` → parse `MemoryRecord` fields from response
- [x] **Contradiction detection** — retrieve top-5 semantically similar memories, call contradiction prompt, set `superseded_by` on conflicting records
- [x] **Tag assignment** — call tagging prompt, resolve tags against tag tree (create new tags if needed), persist to `memory_tags` table
- [x] **End-to-end integration test** — `tests/integration/test_pipeline.py::test_full_pipeline_stores_memory` passes with stub LLM
- [x] **Tag consolidation endpoint** — `POST /api/v1/admin/consolidate` implemented in `src/persistag/services/consolidation.py`

---

## Stage 1b — Data Model and Schema Hardening (COMPLETE)

These items improve correctness and schema integrity before the MCP server is built on top.

- [x] **Enum fields** — converted `memory_type`, `scope`, `source_type`, `memory_category`, `epistemological_status`, and `contradiction_strategy` to `str, Enum` classes in `models.py`; Postgres migration in `migrations/versions/002_schema_v2.py`
- [x] **`epistemological_status` field** — `EpistemologicalStatus` enum (`fact`, `opinion`, `belief`, `preference`, `hypothesis`, `intention`) on `MemoryRecord`; replaces `is_opinion: bool`; extraction prompt requests it; `_coerce_enum()` handles LLM string coercion
- [x] **`memory_category` field** — `MemoryCategory` enum on `MemoryRecord`; `BELIEF` renamed to `VALUE` to avoid confusion with `EpistemologicalStatus.BELIEF`; values: `trait`, `state`, `value`, `goal`, `anti_goal`, `relationship`, `event`, `procedure`, `environment`, `skill`, `constraint`, `habit`, `identity`, `knowledge`, `uncategorized`
- [x] **`scope` field** — `MemoryScope` enum (`global`/`session`) on `MemoryRecord`; extraction prompt emits scope; `_coerce_enum()` in ingestion
- [x] **`source_type` / `source_mcp_tool` / `source_document_id`** — added to `MemoryRecord` and migration 002; wired into ingestion pipeline
- [x] **`source.*` tag subtree** — seeded in migration 002 (`source.conversation`, `source.web-search`, `source.notes`, `source.document`, `source.system`, `source.mcp`); tagging prompt instructs LLM to assign one source tag; protected from LLM proposals and consolidation pruning
- [x] **`users` table** — `users` table with `external_id`, counters, per-user question settings; `upsert_user()` / `get_user()` / `increment_user_stats()` / `update_user_settings()` in postgres store
- [x] **`clarification_questions` table** — table + `ClarificationQuestion` model with `priority` (`QuestionPriority` enum), `status` (`QuestionStatus`), `presented_to_user`, `presented_at`, `auto_answerable`, `mcp_tool_hint`, `auto_answer_attempted`, `auto_answer_attempted_at`; full CRUD in postgres store
- [x] **`users` table per-user question settings** — `max_active_questions`, `question_stale_days`, `max_question_length` columns (NULL = use global default from `ConsolidationSettings`)
- [x] **`turn_index` auto-increment** — `IngestTurnRequest.turn_index` is now `Optional[int]`; `get_next_turn_index()` queries `MAX(turn_index)+1` when not provided
- [x] **Hash dedup counter updates** — `increment_user_stats()` called unconditionally in `enqueue_turn()` even on SHA-256 dedup hit
- [x] **`content_hash` and `storage_bytes`** — added to `EpisodicEntry`; SHA-256 of content + UTF-8 byte length computed at ingest time
- [x] **`projects` tag rename** — root tag renamed from `project` to `projects` in seed migration
- [x] **`context.system.*` tag subtree** — seeded in migration 002 (`context.system.claude-code`, `context.system.claude-desktop`, `context.system.cursor`, `context.system.n8n`, `context.system.web`)
- [x] **`system_context` boost at retrieval** — `RetrieveRequest` accepts optional `system_context`; `RetrievalSettings.system_context_boost = 1.2`
- [x] **Hash dedup episodic log guarantee** — `episodic_log` always written unconditionally; extraction job suppressed on dedup (Stage 1.5 in pipeline)
- [x] **Protected tag subtrees** — `source.*` and `context.system.*` excluded from `prune_deprecated_tags()` in postgres store and from tagging LLM proposals in `_assign_tags()`; never merged/pruned by consolidation
- [x] **Consolidation cron as env var** — `ConsolidationSettings` with `PERSISTAG_CONSOLIDATION__CRON` (`"disabled"` to skip scheduler), `STALE_SESSION_HOURS`, `MAX_QUESTIONS_PER_RUN`, `MAX_ACTIVE_QUESTIONS`, `QUESTION_STALE_DAYS`, `MAX_QUESTION_LENGTH`; `LLMProvider` Protocol created in `llm/base.py` so `ConsolidationService` accepts both prod and stub LLMs
- [x] **Coreference resolution in extraction** — `get_recent_turns()` fetches 3 prior turns; passed to `extraction_user()` as read-only prior context; prompt includes coreference resolution guidance

Remaining Stage 1b items (deferred to Stage 2/3):
- [x] **Subtag auto-expansion in filters** — when a tag filter like `person.preferences` is applied, expand to include all descendants via the tag closure table before constructing the Qdrant filter
- [x] **Tag merge subtree rules** — implement full parent/child merge logic in `ConsolidationService`: leaf→leaf, parent→parent (reparent children), parent→child (collapse), child→parent; run contradiction check on moved memories (DESIGN §7.3)
- [x] **Question-answer detection in ingestion (Stage 4.5)** — after tag assignment, check if the turn answers any pending `ClarificationQuestion` via embedding similarity + LLM confirm; mark question answered and ingest the answer as a new memory (DESIGN §5.2 Stage 4.5)

---

## Stage 2 — MCP Server (CORE COMPLETE)

- [x] Create `src/persistag/mcp/` package
- [x] Implement MCP server with 14 tools (per DESIGN §9b.1):
  - [x] `remember_turn` — ingest a conversation turn (turn_index optional)
  - [x] `memory_retrieve` — hybrid retrieval with filters, session_id, system_context header
  - [x] `memory_store` — explicit fact storage; passes through full 5-stage pipeline via synthetic ingest turn; supports is_opinion, pinned, scope, source_mcp_tool
  - [x] `memory_context` — session start context block (pinned + recent high-importance + session-scoped + pending questions)
  - [x] `memory_get` — fetch single memory by ID with full temporal history
  - [x] `memory_pin` / `memory_unpin` — toggle pinned flag
  - [x] `memory_get_questions` — return pending clarification questions; marks them presented
  - [x] `conversation_search` — full-text search over episodic log (tsvector/tsquery + date/session filters)
  - [x] `memory_search_tags` — keyword/description search over the full tag tree
  - [x] `memory_list_tags` — list full tag hierarchy with memory counts; optional root subtree filter
  - [x] `tag_create` / `tag_merge` / `tag_rename` — taxonomy management; protected subtrees blocked
- [x] `.mcp.json` config file for Claude Code users
- [x] `mcp>=1.0` added to `pyproject.toml` and `uv.lock`
- [x] Wire MCP server into `main.py` lifespan alongside FastAPI (optional — server runs standalone)
- [x] Add MCP integration tests
- [x] Add REST endpoints for new resources: `POST /api/v1/memories/{id}/pin`, `POST /api/v1/memories/{id}/unpin`, `GET /api/v1/questions`, `PATCH /api/v1/questions/{id}`, `GET /api/v1/conversations`, `POST /api/v1/conversations/search`

---

## Stage 2b — Extraction Prompt Improvements (COMPLETE)

- [x] **Coreference resolution** — 3 prior turns passed as read-only context to Stage 2 extraction LLM; `extraction_user()` conditionally includes prior context with coreference resolution guidance
- [x] **Epistemological status** — extraction prompt emits `epistemological_status`; old `is_opinion` field removed
- [x] **Explicit memory requests** — extraction prompt treats "I want you to know...", "remember that...", "my name is..." with importance ≥ 8 and `pinned=true` for identity facts
- [x] **Scope classification** — extraction prompt emits `scope: "session"` for temporary states and `scope: "global"` for persistent facts
- [x] **`memory_category` classification** — extraction prompt emits `memory_category` from the full enum; `MemoryCategory.BELIEF` renamed to `VALUE` to avoid confusion with `EpistemologicalStatus`
- [x] **Source tag assignment** — tagging prompt rule 5 blocks LLM from assigning `source.*` or `context.system.*` tags; those come from pipeline metadata only
- [x] **Updated `llm_responses.json`** fixture with all new fields (`pinned`, `epistemological_status`, `memory_category`, `scope`); tag paths updated from `person.preferences` to `user.preferences`

---

## Stage 2c — Pipeline MCP Tool Plugins (COMPLETE)

Allows the pipeline LLM to call external MCP tools during its own AI procedures (DESIGN §4b).

- [x] Create `src/persistag/llm/mcp_registry.py` — `PipelineMCPRegistry` class: launches configured MCP server subprocesses at startup, keeps connections alive, routes `call_tool()` to the right server
- [x] Add `PERSISTAG_PIPELINE_MCP__TOOLS` env var — JSON array of MCP server definitions with `name`, `command`, `args`, `env`, `available_in_stages`; also `PERSISTAG_PIPELINE_MCP__TOOL_CALL_MAX_ROUNDS`
- [x] Upgrade `PipelineLLMProvider.complete_json()` to a tool-calling loop when pipeline MCP tools are configured for the current stage (pass `stage=` kwarg)
- [x] Wire source attribution: pipeline-MCP-produced memories get `source_type=MCP_TOOL` and `source_mcp_tool=<server_name>` (via `mcp_servers_used` list threaded through ingestion pipeline)
- [ ] Add integration test: reflection stage calls stub MCP tool and attributes the result correctly

---

## Stage 3 — Consolidation Improvements (COMPLETE)

- [x] **Contradiction check during retag** — after any tag merge/split/reassign, run contradiction detection on affected memories (DESIGN §7.3)
- [x] **Clarification question generation** — `_question_generation_pass()` in `ConsolidationService` emits `ClarificationQuestion` records with cosine dedup (threshold 0.90) and per-user `max_active_questions` limit
- [x] **Derivation pass** — `_derivation_pass()` scans `SESSION`-scoped and `STATE`-category memories; derives `GLOBAL` reflections and emits questions (DESIGN §9a.1)
- [x] **Importance escalation** — `_importance_escalation_pass()` nudges importance +0.05 for memories with 10+ accesses (DESIGN §9a.2); `PostgresStore.bump_importance()` added
- [x] **Stale state cleanup** — `PostgresStore.expire_stale_session_memories()` soft-expires `SESSION`-scoped memories older than `stale_session_hours` hours (DESIGN §9a.3)
- [x] **Question generation pass** — `_question_generation_pass()` scans top-50 memories per user; cosine dedup via embedder; exact-text dedup via `question_exists_similar()`; respects `max_active_questions` and `max_questions_per_run`; assigns `QuestionPriority` (DESIGN §7.3)
- [x] **Auto-answer via pipeline MCP** — if `auto_answerable=True` and matching pipeline MCP tool is configured, attempt answer during consolidation; store as `status=auto_answered` without user interaction (DESIGN §7.3 §4b)
- [x] **Stale question cleanup pass** — `_stale_question_cleanup_pass()` dismisses NORMAL/LOW questions where `presented_to_user=True` and `presented_at < now() - question_stale_days`; CRITICAL questions never auto-dismissed (DESIGN §7.3)
- [x] **Consolidation cron config** — `PERSISTAG_CONSOLIDATION__CRON` env var already wired; `"disabled"` skips scheduler; `MAX_ACTIVE_QUESTIONS`, `QUESTION_STALE_DAYS`, `MAX_QUESTION_LENGTH`, `MAX_QUESTIONS_PER_RUN` all in `ConsolidationSettings` (DESIGN §11)
- [x] **Consolidation pipeline** — nightly: merge near-duplicate tags → split overloaded tags → prune deprecated → reflections → derivation → importance escalation → stale SESSION cleanup → question generation → stale question cleanup (per-user loop in `_user_passes()`)

---

## Stage 4 — UI (COMPLETE)

React + Vite + TypeScript UI in `src/apps/web-ui/`, managed through the Nx workspace. Connects to the PersisTag REST API via `VITE_API_BASE` env var (default `http://localhost:8005`).

- [x] Memory browser (list, search, filter by tag/date/scope/category)
- [x] Tag editor (tree view, merge, rename)
- [x] Graph view (memory relationship visualization)
- [x] Clarification questions panel (list pending questions, answer or dismiss)
- [x] Connect to REST API
- [x] **API contract generation** — `scripts/generate-api-contracts.mjs` generates `src/packages/api-types/src/index.ts` (Zod schemas + TypeScript types) from the FastAPI OpenAPI schema; `src/packages/api-client/` is now a fully typed HTTP client; hand-written `src/apps/web-ui/src/types/api.ts` removed; CI workflow (`.github/workflows/api-contracts.yml`) fails on contract drift
- [x] **`response_model=` completions** — `AuthModeResponse`, `DeleteMemoriesResponse`, `QuestionsResponse` added to `models.py`; `response_model=` added to `GET /api/v1/auth/mode`, `GET /api/v1/memories/{id}/history`, `DELETE /api/v1/memories`, `GET /api/v1/tags`, `GET /api/v1/questions/`, `PATCH /api/v1/questions/{id}`, `GET /api/v1/admin/consolidate/status` so all endpoints emit clean OpenAPI schemas

---

## Stage 5 — Ops & Hardening

- [x] **Prometheus metrics** — `GET /metrics` endpoint (public, no auth); `prometheus-client` added to deps; counters/histograms/gauge for ingestion turns, facts, latency, retrieval latency, results count, job queue depth, embedding cache hits/misses; instrumented in `main.py` and `jobs/worker.py`; metrics module at `src/persistag/metrics.py`
- [x] **Helm chart** — `deploy/helm/` with Chart.yaml, values.yaml, and templates (deployment, service, configmap, secret, ingress, hpa, serviceaccount); bundled Postgres StatefulSet (postgres:17) and qdrant/qdrant sub-chart as optional deps; postgres init SQL in ConfigMap; existingSecret support for Vault/ESO
- [x] **Kubernetes manifests** — covered by Helm chart; `deploy/helm/` is the production deployment artefact

---

## Nice-to-haves / Debt

- [x] **Embedding caching** — `CachedEmbeddingProvider` wraps any `EmbeddingProvider`; LRU keyed on text; `PERSISTAG_EMBEDDING__CACHE_SIZE` env var (default 1024, 0 = disabled); cache hits/misses tracked via Prometheus counters; wired into `make_embedding_provider()`; unit tests in `tests/unit/test_embedding_cache.py`
- [ ] **NER-based entropy** — current entropy scoring is heuristic-only; add spaCy NER for named-entity bonus
- [x] **Expand unit test coverage** — added `TestExtractContradictionList`, `TestImportanceBoostLogic`, `TestSourceAttributionLogic` to `test_ingestion_helpers.py`; `test_embedding_cache.py` for `CachedEmbeddingProvider`; `test_ratelimit.py` for `RateLimitMiddleware`/`TokenBucket`; 307 unit tests total
- [x] **Test user creation** — `ensure_test_user()` helper added to `tests/conftest.py`; calls `postgres.upsert_user(user_id)` to guarantee the user row exists before any ingest/retrieve operations in integration tests
- [x] **Structured logging** — `_RequestIDMiddleware` in `main.py`; reads/generates `X-Request-ID`, binds `request_id`/`method`/`path` into structlog context for the duration of each request; echoed in response header; debug log on completion with status + duration_ms
- [x] **Rate limiting** — `RateLimitMiddleware` in `src/persistag/ratelimit.py`; token-bucket per user_id; separate ingest (5 req/s) and retrieve (10 req/s) buckets; burst multiplier; LRU eviction at 10k users; admin scope exempt; returns HTTP 429 with `Retry-After`; 11 unit tests
- [ ] **Future: user-facing question pings** — system that proactively surfaces clarification questions to the user outside of conversation (webhook, notification service, etc.)

---

## Key Files Reference

| Area | File |
|------|------|
| FastAPI app & routes | [src/persistag/main.py](src/persistag/main.py) |
| Pydantic models | [src/persistag/models.py](src/persistag/models.py) |
| Ingestion pipeline | [src/persistag/services/ingestion.py](src/persistag/services/ingestion.py) |
| Retrieval pipeline | [src/persistag/services/retrieval.py](src/persistag/services/retrieval.py) |
| Consolidation | [src/persistag/services/consolidation.py](src/persistag/services/consolidation.py) |
| LLM wrapper (LiteLLM) | [src/persistag/llm/pipeline.py](src/persistag/llm/pipeline.py) |
| Prompt templates | [src/persistag/processing/prompts.py](src/persistag/processing/prompts.py) |
| BM25 + entropy scoring | [src/persistag/processing/sparse.py](src/persistag/processing/sparse.py) |
| Cross-encoder + MMR | [src/persistag/processing/reranker.py](src/persistag/processing/reranker.py) |
| PostgreSQL storage | [src/persistag/storage/postgres.py](src/persistag/storage/postgres.py) |
| Qdrant storage | [src/persistag/storage/qdrant.py](src/persistag/storage/qdrant.py) |
| Tag cache | [src/persistag/storage/tag_cache.py](src/persistag/storage/tag_cache.py) |
| Background worker | [src/persistag/jobs/worker.py](src/persistag/jobs/worker.py) |
| Design spec | [ai/DESIGN.md](ai/DESIGN.md) |
| Integration tests | [tests/integration/test_pipeline.py](tests/integration/test_pipeline.py) |
| Stub LLM fixture | [tests/fixtures/stub_llm.py](tests/fixtures/stub_llm.py) |
