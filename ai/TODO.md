# MemoryWeave TODO

Current status: **Stage 1 complete**. Core REST API, retrieval pipeline, storage, job queue, LLM ingestion pipeline, and tag consolidation are production-ready. Remaining work is the MCP server, UI, and ops hardening (Stages 2–4).

---

## Stage 1 — Finish LLM Ingestion Pipeline (COMPLETE)

- [x] **Extraction** — wire `prompts.py` extraction prompt through `llm/pipeline.py` → parse `MemoryRecord` fields from response
- [x] **Contradiction detection** — retrieve top-5 semantically similar memories, call contradiction prompt, set `superseded_by` on conflicting records
- [x] **Tag assignment** — call tagging prompt, resolve tags against tag tree (create new tags if needed), persist to `memory_tags` table
- [x] **End-to-end integration test** — `tests/integration/test_pipeline.py::test_full_pipeline_stores_memory` passes with stub LLM
- [x] **Tag consolidation endpoint** — `POST /api/v1/admin/consolidate` implemented in `src/memoryweave/services/consolidation.py`

---

## Stage 1b — Data Model and Schema Hardening

These items improve correctness and schema integrity before the MCP server is built on top.

- [ ] **Enum fields** — convert `memory_type`, `scope`, `source_type`, `memory_category`, `epistemological_status`, and `contradiction_strategy` from string literals to Python `Enum` classes in `models.py` and Postgres `ENUM` types in migrations (see DESIGN §3.1)
- [ ] **`epistemological_status` field** — add `EpistemologicalStatus` enum (`fact`, `opinion`, `belief`, `preference`, `hypothesis`, `intention`) to `MemoryRecord`; replaces the former `is_opinion: bool` — extraction prompt already emits it (DESIGN §3.1, §5.2)
- [ ] **`memory_category` field** — add `MemoryCategory` enum (`trait`, `state`, `belief`, `goal`, `anti_goal`, `relationship`, `event`, `procedure`, `environment`, `skill`, `constraint`, `habit`, `identity`, `knowledge`, `uncategorized`) to `MemoryRecord`; index as Qdrant payload field
- [ ] **`scope` field** — add `MemoryScope` enum (`global`/`session`) to `MemoryRecord`; update Qdrant filter in retrieval to exclude `SESSION` memories from non-originating sessions
- [ ] **`source_type` / `source_mcp_tool` / `source_document_id`** — add to `MemoryRecord` and migrations; wire into ingestion (DESIGN §3.2)
- [ ] **`source.*` tag subtree** — seed `source.conversation`, `source.web-search`, `source.notes`, `source.document`, `source.system`, `source.mcp` in initial migration; instruct tagging LLM to assign one source tag per memory
- [ ] **`users` table** — add `users` table with `external_id` (unique string), `total_turns_ingested`, `total_bytes_ingested`, `total_memories_stored`; update all FK references from `user_id: str` to `user_id: UUID` (resolve via `external_id` on each request)
- [ ] **`clarification_questions` table** — add table + `ClarificationQuestion` model with `priority` (`QuestionPriority` enum), `presented_to_user`, `presented_at`, `auto_answerable`, `mcp_tool_hint`, `auto_answer_attempted`, `auto_answer_attempted_at` (DESIGN §3.5)
- [ ] **`users` table per-user question settings** — add `max_active_questions`, `question_stale_days`, `max_question_length` columns (NULL = use global default); add `PATCH /api/v1/admin/user/{id}/settings` endpoint (DESIGN §3.7)
- [ ] **`turn_index` auto-increment** — if `turn_index` not provided in ingest request, query `MAX(turn_index) + 1` for `(user_id, session_id)` (DESIGN §5.1)
- [ ] **Hash dedup counter updates** — even on SHA-256 hash hit (exact duplicate), increment `users.total_turns_ingested` and `users.total_bytes_ingested` (DESIGN §5.2 Stage 1.5)
- [ ] **`context_hash` and `storage_bytes`** — add to `EpisodicEntry` (DESIGN §3.4)
- [ ] **`projects` tag rename** — rename root tag from `project` to `projects` (plural) in seed migration and tag cache
- [ ] **`context.system.*` tag subtree** — seed `context.system.claude-code`, `context.system.claude-desktop`, `context.system.cursor`, `context.system.n8n`, `context.system.web` in migration
- [ ] **`system_context` boost at retrieval** — accept optional `system_context` param on `/api/v1/retrieve`; apply `×1.2` score multiplier to memories tagged `context.system.<value>` (DESIGN §9.3)
- [ ] **Subtag auto-expansion in filters** — when a tag filter like `person.preferences` is applied, expand to include all descendants via the tag closure table before constructing the Qdrant filter
- [ ] **Hash dedup episodic log guarantee** — verify Stage 1 always writes to `episodic_log` unconditionally; only Stage 1.5 suppresses the extraction job queue (DESIGN §5.2)
- [ ] **Protected tag subtrees** — `source.*` and `context.system.*` must be excluded from consolidation's similarity-based merge scan; never presented to tagging LLM as options; never pruned even when empty (DESIGN §7.1)
- [ ] **Tag merge subtree rules** — implement full parent/child merge logic in `ConsolidationService`: leaf→leaf, parent→parent (reparent children), parent→child (collapse), child→parent; run contradiction check on moved memories (DESIGN §7.3)
- [ ] **Consolidation cron as env var** — `MEMORYWEAVE_CONSOLIDATION__CRON`; value `"disabled"` skips the built-in scheduler entirely; add `MEMORYWEAVE_CONSOLIDATION__STALE_SESSION_HOURS` and `MEMORYWEAVE_CONSOLIDATION__MAX_QUESTIONS_PER_RUN` (DESIGN §11 config)
- [ ] **Question-answer detection in ingestion (Stage 4.5)** — after tag assignment, check if the turn answers any pending `ClarificationQuestion` via embedding similarity + LLM confirm; mark question answered and ingest the answer as a new memory (DESIGN §5.2 Stage 4.5)

---

## Stage 2 — MCP Server

File `src/memoryweave/mcp/server.py` does not exist yet.

- [ ] Create `src/memoryweave/mcp/` package
- [ ] Implement MCP server with these 14 tools (per DESIGN §9b.1):
  - [ ] `remember_turn` — ingest a conversation turn (turn_index optional)
  - [ ] `memory_retrieve` — hybrid retrieval with filters, session_id, system_context
  - [ ] `memory_store` — explicit fact storage with epistemological_status, pinned, scope, source fields
  - [ ] `memory_context` — session start context block (pinned + recent + questions)
  - [ ] `memory_get` — fetch single memory by ID with history
  - [ ] `memory_pin` / `memory_unpin` — toggle pinned flag
  - [ ] `memory_get_questions` — return pending clarification questions
  - [ ] `conversation_search` — full-text + semantic search over episodic log
  - [ ] `memory_search_tags` — semantic search over tag tree
  - [ ] `tag_create` / `tag_merge` / `tag_rename` — taxonomy management
- [ ] Wire MCP server into `main.py` lifespan alongside FastAPI
- [ ] Add MCP integration tests
- [ ] Add REST endpoints for new resources: `POST /api/v1/memories/{id}/pin`, `GET /api/v1/questions`, `PATCH /api/v1/questions/{id}`, `GET /api/v1/conversations`, `POST /api/v1/conversations/search`

---

## Stage 2b — Extraction Prompt Improvements

- [ ] **Coreference resolution** — pass the 3 prior turns as read-only context to Stage 2 extraction LLM so "it", "that project", "he" etc. can be resolved (DESIGN §5.2)
- [ ] **Epistemological status** — update extraction prompt to emit `epistemological_status` (fact/opinion/belief/preference/hypothesis/intention); remove any reference to old `is_opinion` field
- [ ] **Explicit memory requests** — update extraction prompt to treat "I want you to know...", "remember that...", "my name is..." with importance ≥ 8 and `pinned=true` for identity facts
- [ ] **Scope classification** — update extraction prompt to emit `scope: "session"` for temporary states and `scope: "global"` for persistent facts
- [ ] **`memory_category` classification** — update extraction prompt to emit `memory_category` from the full enum (now includes `skill`, `constraint`, `habit`, `identity`, `knowledge`)
- [ ] **Source tag assignment** — update tagging prompt to always assign one `source.*` tag; block tagging LLM from assigning `source.*` or `context.system.*` tags directly (those come from pipeline metadata only)
- [ ] **Update `llm_responses.json`** fixture with new fields so existing integration tests don't break

---

## Stage 2c — Pipeline MCP Tool Plugins

Allows the pipeline LLM to call external MCP tools during its own AI procedures (DESIGN §4b).

- [ ] Create `src/memoryweave/llm/mcp_registry.py` — `PipelineMCPRegistry` class: launches configured MCP server subprocesses at startup, keeps connections alive, routes `call_tool()` to the right server
- [ ] Add `MEMORYWEAVE_PIPELINE_MCP_TOOLS` env var — JSON array of MCP server definitions with `name`, `command`, `args`, `env`, `available_in_stages`
- [ ] Upgrade `PipelineLLMProvider.complete_json()` to a tool-calling loop when pipeline MCP tools are configured for the current stage
- [ ] Wire source attribution: pipeline-MCP-produced memories get `source_type=MCP_TOOL` and `source_mcp_tool=<server_name>`
- [ ] Add integration test: reflection stage calls stub MCP tool and attributes the result correctly

---

## Stage 3 — Consolidation Improvements

- [ ] **Contradiction check during retag** — after any tag merge/split/reassign, run contradiction detection on affected memories (DESIGN §7.3)
- [ ] **Clarification question generation** — add consolidation pass that emits `ClarificationQuestion` records for ambiguous/conflicting memory clusters (DESIGN §7.3)
- [ ] **Derivation pass** — scan `SESSION`-scoped and `STATE`-category memories for persistent patterns; derive `GLOBAL` reflections and emit questions (DESIGN §9a.1)
- [ ] **Importance escalation** — memories accessed 10+ times since last consolidation get importance nudged up (DESIGN §9a.2)
- [ ] **Stale state cleanup** — expire `SESSION`-scoped memories older than 24 hours by setting `t_valid_end` (DESIGN §9a.3)
- [ ] **Question generation pass** — scan all memories per user; emit `ClarificationQuestion` for ambiguity/contradictions/gaps; deduplicate against existing pending questions (cosine > 0.90 = skip); check if answerable from existing memories first; respect `max_active_questions` per-user limit; assign `QuestionPriority` (DESIGN §7.3)
- [ ] **Auto-answer via pipeline MCP** — if `auto_answerable=True` and matching pipeline MCP tool is configured, attempt answer during consolidation; store as `status=auto_answered` without user interaction (DESIGN §7.3 §4b)
- [ ] **Stale question cleanup pass** — dismiss NORMAL/LOW questions where `presented_to_user=True` and `presented_at < now() - question_stale_days`; CRITICAL questions are never auto-dismissed; re-flag for next session (DESIGN §7.3)
- [ ] **Consolidation cron config** — wire `MEMORYWEAVE_CONSOLIDATION__CRON` env var; value `"disabled"` skips built-in scheduler; add `MAX_ACTIVE_QUESTIONS`, `QUESTION_STALE_DAYS`, `MAX_QUESTION_LENGTH` config vars (DESIGN §11)
- [ ] **Consolidation CronJob** — nightly: merge near-duplicate tags → split overloaded tags → generate reflections → question generation pass → auto-answer pass → stale question cleanup → stale SESSION memory cleanup

---

## Stage 4 — UI

Directory `ui/` does not exist yet.

- [ ] Memory browser (list, search, filter by tag/date/scope/category)
- [ ] Tag editor (tree view, merge, rename)
- [ ] Graph view (memory relationship visualization)
- [ ] Clarification questions panel (list pending questions, answer or dismiss)
- [ ] Connect to REST API

---

## Stage 5 — Ops & Hardening

- [ ] **Prometheus metrics** — add `/metrics` endpoint; instrument ingestion latency, retrieval latency, job queue depth
- [ ] **Helm chart** — `deploy/helm/` directory; values for Postgres, Qdrant, replicas, resource limits
- [ ] **Kubernetes manifests** — update `deploy/` for production deployment

---

## Nice-to-haves / Debt

- [ ] **Embedding caching** — add LRU cache for repeated embeddings in `processing/embedding.py`
- [ ] **NER-based entropy** — current entropy scoring is heuristic-only; add spaCy NER for named-entity bonus
- [ ] **Expand unit test coverage** — ingestion pipeline stages have no unit tests yet; add with `tests/fixtures/stub_llm.py`
- [ ] **Test user creation** — `scripts/ingest_turns.py` already calls `ensure_user_exists()` which creates the user via first-ingest upsert; integration tests in `tests/integration/` should do the same in their fixtures — add `ensure_test_user()` helper to `tests/conftest.py`
- [ ] **Structured logging** — add request IDs and trace context to log lines
- [ ] **Future: user-facing question pings** — system that proactively surfaces clarification questions to the user outside of conversation (webhook, notification service, etc.)

---

## Key Files Reference

| Area | File |
|------|------|
| FastAPI app & routes | [src/memoryweave/main.py](src/memoryweave/main.py) |
| Pydantic models | [src/memoryweave/models.py](src/memoryweave/models.py) |
| Ingestion pipeline | [src/memoryweave/services/ingestion.py](src/memoryweave/services/ingestion.py) |
| Retrieval pipeline | [src/memoryweave/services/retrieval.py](src/memoryweave/services/retrieval.py) |
| Consolidation | [src/memoryweave/services/consolidation.py](src/memoryweave/services/consolidation.py) |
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
