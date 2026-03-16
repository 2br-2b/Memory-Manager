# MemoryWeave — System Design Specification

**Version:** 0.3  
**Status:** Stage 1 complete, Stage 2 (MCP) in progress  
**Target deployment:** Kubernetes (Helm) + Docker Compose (dev/test)

---

## 1. Overview

MemoryWeave is a self-contained long-term memory service for LLM agents. It is built in stages:

- **Stage 1 (complete):** Core storage + ingestion pipeline + retrieval + minimal FastAPI test interface
- **Stage 2 (next):** MCP server — any MCP-compatible host (Claude, N8n, OpenClaw, Cursor) connects without per-service integration work
- **Stage 3 (planned):** Full management UI — graph view, tag editor, memory browser
- **Stage 4 (planned):** Production hardening — Helm chart, HPA, consolidation CronJob, Prometheus

The system stores memories in **Qdrant** (vector + sparse search) and **PostgreSQL** (relational metadata, tag ontology, episodic log, temporal records, job queue). There is no Redis dependency.

**Primary interface (Stage 2 onwards): MCP.** Any MCP-compatible LLM host connects without custom integration work. MemoryWeave uses its own internal **pipeline LLM** (configured via LiteLLM) for background work: extraction, tagging, and contradiction detection. The pipeline LLM is entirely separate from the host LLM.

### Design Goals

- **MCP-first, host-agnostic:** Any MCP-compatible host connects without custom integration. N8n, Claude, OpenClaw, Cursor all work identically.
- **Pipeline LLM via LiteLLM:** Internal pipeline LLM is configured with a LiteLLM model string (`ollama/llama3.2:3b`, `openai/gpt-4o-mini`, `anthropic/claude-haiku-4-5`, etc.). No callbacks, no coupling to the host.
- **Retrieval-first:** Hybrid search (dense + sparse BM25) with Qdrant server-side RRF, cross-encoder reranking, temporal decay, and MMR diversity reranking.
- **Temporal integrity:** Facts are never deleted — they are invalidated. Bi-temporal records, contradiction detection at write time, point-in-time queries.
- **Hierarchical tags with controlled growth:** Tags form a tree. The pipeline LLM creates new leaf tags at ingestion. The host LLM can create, rename, and merge tags via MCP tools. Consolidation merges near-duplicates nightly.
- **Memory pinning:** Pinned memories bypass temporal decay and are always included in retrieval.
- **MMR diversity:** Maximal Marginal Relevance post-processing prevents near-duplicate memories dominating results.
- **Minimal infrastructure:** Two dedicated services (Postgres + Qdrant). No Redis, no message broker.
- **Docker-native:** Single-image service, Helm chart for Kubernetes, Docker Compose for local development.

### Why Dedicated Postgres and Qdrant (Not Shared Cluster Instances)

Both are deployed as dedicated instances within the MemoryWeave Helm release rather than reusing existing cluster databases. The reasons:

- **Resource isolation:** MemoryWeave's nightly consolidation job does full table scans and batch writes. Running this against a shared Postgres would spike I/O and compete for connections with Nextcloud, N8n, and other services.
- **Schema ownership:** Alembic migrations need to own the full schema. Running migrations against a shared database risks interference with other services' tables.
- **Independent tuning:** The Postgres instance can be tuned specifically for MemoryWeave's workload (larger `work_mem` for sort-heavy queries, `maintenance_work_mem` for indexing) without affecting other services.
- **Independent backup:** Memory data can be snapshotted and restored independently.
- **Simpler operations:** Bringing MemoryWeave down for maintenance has no side-effects on other services.

The overhead is negligible — Postgres at this scale idles at ~100–150MB RAM.

### Why No Redis

Redis was originally considered for tag caching, dedup locking, and the job queue. Since all three backing stores are now dedicated infrastructure for MemoryWeave only, Redis adds a third service dependency without earning it:

- **Tag cache:** An in-process TTL cache (module-level dict + timestamp) is sufficient. The tag tree changes rarely (only during ingestion tag creation and nightly consolidation). Multiple pods have independent caches that converge within one TTL window. Acceptable inconsistency window.
- **Dedup lock:** Postgres advisory locks (`pg_try_advisory_lock`) provide the same coordination guarantee without a separate service.
- **Job queue:** Postgres `SELECT ... FOR UPDATE SKIP LOCKED` is purpose-built for this pattern and handles MemoryWeave's ingestion volume (personal assistant workload, not high-throughput pipeline) with room to spare. Polling interval of 500ms adds negligible load.
- **IDF table:** Stored in Postgres as a `bm25_idf` table, updated by the consolidation job.

---

## 2. Architecture

```
  LLM Host (Claude / N8n / OpenClaw / Cursor / any MCP client)
       │  calls MCP tools
       ▼
┌─────────────────────────────────────────────────────────────┐
│                        MemoryWeave                          │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  MCP Server (Stage 2)                               │   │
│  │  memory_retrieve  memory_store  memory_get          │   │
│  │  memory_context   memory_search_tags                │   │
│  │  tag_create  tag_merge  tag_rename                  │   │
│  └────────────────────┬────────────────────────────────┘   │
│                        │                                    │
│  ┌─────────────────────▼──────────────────────────────┐    │
│  │  FastAPI REST API  (Stage 1 — test interface)       │    │
│  │  /api/v1/ingest  /api/v1/retrieve  /api/v1/tags     │    │
│  │  /api/v1/memories  /api/v1/admin   /ui (Stage 3)    │    │
│  └────────────────────┬────────────────────────────────┘   │
│                        │                                    │
│  ┌─────────────────────▼──────────────────────────────┐    │
│  │                  Service Layer                      │    │
│  │  IngestionService   RetrievalService   TagService   │    │
│  └───────┬─────────────────────────┬───────────────────┘   │
│           │                         │                       │
│  ┌────────▼────────┐   ┌────────────▼──────────────────┐   │
│  │  Pipeline LLM   │   │        Storage Layer           │   │
│  │  (LiteLLM)      │   │  QdrantStore   PostgresStore  │   │
│  │  any provider   │   │  (job queue, advisory locks,   │   │
│  │  via env var    │   │   in-process tag cache)        │   │
│  └─────────────────┘   └───────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

### External Services

| Service | Role | Deployment |
|---|---|---|
| Qdrant | Dense + sparse vector search | Helm subchart (dedicated) |
| PostgreSQL | Metadata, tags, temporal records, episodic log, job queue, IDF table | Helm subchart, plain `postgres:16` image (dedicated) |
| Embedding model | Converts text to vectors | Configurable (Ollama or local sentence-transformers) |
| Cross-encoder model | Reranking | Baked into service image at build time |

---

## 3. Data Model

### 3.1 Memory Record

Every stored memory is an atomic, self-contained unit. Both raw text and extracted facts are stored as Memory Records — they differ only in `memory_type`.

```python
@dataclass
class MemoryRecord:
    # Identity
    id: UUID
    user_id: str              # Namespace for multi-user support
    session_id: Optional[str] # Source conversation session

    # Content
    memory_type: Literal["episodic", "semantic", "reflection"]
    content: str              # Always the original text — never discarded
    summary: Optional[str]    # LLM-generated one-line summary (nullable)
    keywords: list[str]       # Extracted key terms for BM25

    # Tags (hierarchical)
    tags: list[str]           # e.g. ["person.preferences.food", "context.location"]
    tag_confidence: dict[str, float]  # tag -> 0.0–1.0 confidence score

    # Temporal (bi-temporal model)
    t_valid_start: datetime   # When the fact became true in the world
    t_valid_end: Optional[datetime]   # None = still valid
    t_system_created: datetime        # When MemoryWeave learned this
    t_system_invalidated: Optional[datetime]  # None = still in system

    # Scoring
    importance: float         # 0.0–1.0, LLM-assigned at creation
    pinned: bool              # Pinned memories bypass decay and are always retrieved
    access_count: int         # Incremented on each retrieval
    last_accessed: datetime

    # Provenance
    source_text: Optional[str]        # Original conversation chunk (if semantic)
    source_memory_ids: list[UUID]     # Parent memories (if reflection)
    superseded_by: Optional[UUID]     # Points to newer record if invalidated
    contradicts: list[UUID]           # IDs of memories this contradicts
    contradiction_checked: bool       # False if check was skipped due to LLM error; re-checked by consolidation

    # Vectors (stored in Qdrant, referenced here by ID)
    qdrant_id: UUID
    qdrant_synced: bool       # False if Qdrant write failed — re-synced on recovery
```

### 3.2 Tag Node

Tags form a tree stored in PostgreSQL. The path encodes the full hierarchy using dot notation.

```python
@dataclass
class TagNode:
    id: UUID
    path: str               # Full dotted path: "person.preferences.food"
    label: str              # Leaf label: "food"
    parent_path: Optional[str]
    description: str        # LLM-generated definition of what belongs here
    depth: int              # 0 for root nodes
    created_at: datetime
    memory_count: int       # Denormalized count for consolidation decisions
    is_deprecated: bool     # True if merged into another tag (never deleted)
    deprecated_replaced_by: Optional[str]  # Path of replacement tag
    split_from: Optional[str]  # If this tag was created by splitting a parent
```

Tag paths use dot notation: `person.preferences.food`, `context.location.current`, `project.status`. Depth is capped at **5 levels** to prevent runaway nesting.

### 3.3 Episodic Log Entry

Raw conversation turns are logged before extraction. This is the ground truth — nothing is discarded before it lands here.

```python
@dataclass
class EpisodicEntry:
    id: UUID
    user_id: str
    session_id: str
    turn_index: int
    role: Literal["user", "assistant", "system"]
    content: str
    timestamp: datetime
    processed: bool          # Has IngestionService extracted memories from this?
    entropy_score: float     # Computed at log time, used for filtering
    importance_flag: bool    # True if entropy > threshold — worth processing
```

### 3.4 Ingestion Job

Jobs are stored in Postgres and consumed by workers using `SKIP LOCKED`.

```python
@dataclass
class IngestionJob:
    id: UUID
    user_id: str
    session_id: Optional[str]
    status: Literal["queued", "processing", "done", "failed", "partial"]
    priority: int             # 1=high, 2=normal, 3=low
    payload: dict             # Serialized turn or batch data
    turns_submitted: int
    turns_processed: int
    facts_extracted: int
    retry_count: int
    next_retry_at: Optional[datetime]  # For delayed retries
    error_message: Optional[str]
    created_at: datetime
    started_at: Optional[datetime]
    completed_at: Optional[datetime]
```

---

## 4. Pipeline LLM (LiteLLM)

MemoryWeave uses **LiteLLM** for all internal pipeline LLM calls (extraction, tagging, contradiction detection, consolidation). This is completely separate from the host LLM used by MCP clients.

### 4.1 Configuration

Set a single environment variable with a LiteLLM model string:

```bash
# Local (Ollama — recommended for homelab)
MEMORYWEAVE_PIPELINE_LLM__MODEL=ollama/llama3.2:3b
MEMORYWEAVE_PIPELINE_LLM__API_BASE=http://ollama:11434

# OpenAI
MEMORYWEAVE_PIPELINE_LLM__MODEL=openai/gpt-4o-mini
# (set OPENAI_API_KEY in environment)

# Anthropic
MEMORYWEAVE_PIPELINE_LLM__MODEL=anthropic/claude-haiku-4-5
# (set ANTHROPIC_API_KEY in environment)

# Groq (fast, cheap, good for pipeline tasks)
MEMORYWEAVE_PIPELINE_LLM__MODEL=groq/llama-3.1-8b-instant

# OpenRouter
MEMORYWEAVE_PIPELINE_LLM__MODEL=openrouter/meta-llama/llama-3.1-8b-instruct
```

LiteLLM supports 100+ providers. See https://docs.litellm.ai/docs/providers for the full list.

### 4.2 PipelineLLMProvider

The `PipelineLLMProvider` class wraps LiteLLM with two methods used by all pipeline stages:

```python
class PipelineLLMProvider:
    async def complete(self, system: str, user: str, max_tokens: int = 1000) -> str:
        """Raw completion — returns assistant message content as a string."""

    async def complete_json(self, system: str, user: str, max_tokens: int = 1000) -> Any:
        """
        Complete and parse JSON from the response.
        Strips markdown code fences if present.
        Retries once with an error-correction prompt if parsing fails.
        Raises ValueError if still invalid after retry.
        """

    async def health_check(self) -> bool:
        """Returns True if the configured model is reachable."""
```

### 4.3 Test Stub

For testing, `tests/fixtures/stub_llm.py` provides `StubLLMProvider` — a drop-in replacement that returns deterministic responses from `tests/fixtures/llm_responses.json` keyed by content substring matching. No LLM calls are made.
---

## 5. Ingestion Pipeline

The write path is asynchronous. Callers POST a conversation turn and receive an immediate `202 Accepted`. Processing happens in background workers pulling from the Postgres job queue.

### 5.1 Endpoint

```
POST /api/v1/ingest/turn
{
  "user_id": "john",
  "session_id": "session-abc123",
  "turn_index": 42,
  "role": "user",
  "content": "I moved from New York to Boston last month",
  "timestamp": "2026-03-10T14:22:00Z"
}

→ 202 { "job_id": "...", "status": "queued", "skipped": false }
```

### 5.2 Pipeline Stages

**Stage 1 — Log to Episodic Store (synchronous, <5ms)**

Every turn is written to `episodic_log` immediately, regardless of importance. Entropy score is computed without any LLM call:

```python
def entropy_score(text: str) -> float:
    tokens = tokenize(text)
    if len(tokens) < 3:
        return 0.1

    entity_bonus = min(0.4, 0.15 * count_named_entities(text))
    content_words = [t for t in tokens if not is_stopword(t)]
    avg_rarity = mean(1.0 - corpus_frequency(w) for w in content_words)
    return min(1.0, avg_rarity + entity_bonus)
```

Turns with `entropy_score < 0.35` are logged but **not queued** for extraction. This eliminates ~30–50% of turns before any LLM call.

**Stage 2 — Extraction (async, LLM call)**

```
System: You are a memory extraction assistant. Extract discrete, self-contained facts
from the following conversation turn. Each fact must:
- Be a single statement that is true independently of context
- Resolve all pronouns and references to their full names/values
- Anchor relative time expressions to absolute dates (today = {current_date})
- Be classifiable as: preference, fact, event, relationship, or belief

Return a JSON array:
[{
  "statement": "...",
  "type": "preference|fact|event|relationship|belief",
  "t_valid_start": "ISO-8601 or null",
  "importance": 1-10,
  "contradicts_hint": "short phrase or null"
}]
Return [] if no persistent facts are present.
```

Invalid JSON triggers one retry with a correction prompt. If still invalid, the raw turn is stored as `memory_type="episodic"` without extraction.

**Stage 3 — Contradiction Detection (async, LLM call per fact with hint)**

For each fact with a non-null `contradicts_hint`, retrieve top-5 semantically similar existing memories from Qdrant and present them to the LLM. When a contradiction is detected, set `t_valid_end` on the old memory and link the records. The old fact is archived, not deleted.

**Stage 4 — Tag Assignment (async, LLM call)**

Tag vocabulary is fetched from the in-process cache (falls back to Postgres). The LLM is given the current tag tree and asked to assign 2–5 tags:

```
You are tagging a memory for retrieval. The tag hierarchy uses dot notation.
parent.child.grandchild — deeper = more specific.

Available tags:
{formatted_tag_tree}

Memory: "{statement}"

Rules:
1. Prefer existing tags. Use the most specific applicable tag.
2. You MAY create new leaf tags under existing parents if nothing fits.
   New tags: lowercase-hyphenated, follow existing naming conventions.
3. Assign 2–5 tags total.
4. Return full dot-notation paths.

Return JSON:
{
  "tags": ["path.to.tag", ...],
  "new_tags": [{"path": "parent.child.new-label", "description": "..."}]
}
```

New tags are written to `tag_nodes` immediately and invalidate the in-process tag cache on all workers via a Postgres `NOTIFY` on the `tag_tree_updated` channel.

**Stage 5 — Embedding + Store (async, no LLM)**

Generate dense embedding and BM25 sparse vector, then upsert to Qdrant with full payload. Write metadata to `memory_records`. If Qdrant write fails, set `qdrant_synced=False` and let the recovery task handle it.

---

## 6. Retrieval Pipeline

Target latency budget: **< 300ms** for the full pipeline including reranking.

### 6.1 Endpoint

```
POST /api/v1/retrieve
{
  "user_id": "john",
  "query": "What restaurants might John like?",
  "top_k": 10,
  "filters": {
    "tags": ["person.preferences"],
    "memory_types": ["semantic"],
    "valid_at": "2026-03-10T14:00:00Z"
  },
  "include_invalid": false,
  "rerank": true
}

→ 200 {
  "memories": [...],
  "retrieval_meta": {
    "dense_candidates": 20,
    "sparse_candidates": 20,
    "after_rrf": 20,
    "after_rerank": 10,
    "latency_ms": 87
  }
}
```

### 6.1 Request and Response

```
POST /api/v1/retrieve
{
  "user_id": "john",
  "query": "What restaurants might John like?",
  "top_k": 10,
  "filters": {
    "tags": ["person.preferences"],
    "memory_types": ["semantic"],
    "valid_at": "2026-03-10T14:00:00Z",
    "min_importance": 0.3
  },
  "include_invalid": false,
  "rerank": true,
  "mmr": true
}

→ 200 {
  "memories": [
    {
      "memory": { ...MemoryRecord },
      "score": 0.87,
      "score_breakdown": { "qdrant_rrf": 0.72, "recency": 0.91, "cross_encoder": 0.87 }
    }
  ],
  "context_block": "## Relevant memories

1. [person.preferences.food] ...",
  "retrieval_meta": {
    "dense_sparse_candidates": 20,
    "after_decay": 20,
    "after_rerank": 20,
    "final": 10,
    "latency_ms": 87
  }
}
```

### 6.2 Four-Stage Pipeline

**Stage 1 — Embed query + Qdrant server-side RRF (~10–25ms)**

Both dense and sparse searches run as a single Qdrant prefetch call with server-side RRF fusion:

```python
results = await qdrant.query_points(
    collection_name=f"mw_memories_{user_id}",
    prefetch=[
        Prefetch(query=dense_embedding, using="dense", filter=qdrant_filter, limit=20),
        Prefetch(query=sparse_bm25_vector, using="sparse", filter=qdrant_filter, limit=20),
    ],
    query=FusionQuery(fusion=Fusion.RRF),
    limit=20,
    with_payload=True,
)
```

The `qdrant_filter` enforces `user_id`, `is_valid`, tag subtree membership, optional `valid_at` range, and optional `min_importance`.

**Stage 2 — Temporal decay + pinned boost (~1ms)**

```python
for item in scored:
    if item.memory.pinned:
        item.score = 1.0   # Pinned memories always score maximum
        continue
    hours_since = (now - item.memory.last_accessed).total_seconds() / 3600
    recency = decay_factor ** hours_since   # 0.999/hr, half-life ~29 days
    item.score = 0.6 * item.score + 0.25 * recency + 0.15 * item.memory.importance
```

**Stage 3 — Cross-encoder reranking (~50–200ms, optional)**

Top-20 candidates reranked by `cross-encoder/ms-marco-MiniLM-L-6-v2` in a thread pool executor. Disabled when `rerank=false`.

**Stage 4 — MMR diversity selection**

Maximal Marginal Relevance iteratively selects results that balance relevance with diversity, preventing near-duplicate memories from dominating the top-k:

```python
def apply_mmr(candidates, top_k, mmr_lambda=0.7):
    # Iteratively select: score = lambda * relevance - (1-lambda) * max_similarity_to_selected
    # Similarity = Jaccard on tokenised content
    # lambda=1.0 → pure relevance; lambda=0.0 → pure diversity; default 0.7
```

Disabled when `mmr=false`. Both can be disabled independently.

---

## 7. Tag System

### 7.1 Hierarchical Tag Tree

Stored in Postgres as a closure table. The in-process cache holds the full serialized tree (per-process dict, invalidated via Postgres `LISTEN/NOTIFY`).

Initial seed vocabulary:

```
person
  person.identity          (name, age, occupation)
  person.preferences
    person.preferences.food
    person.preferences.entertainment
    person.preferences.work-style
  person.relationships
  person.health
  person.beliefs
context
  context.location
    context.location.current
    context.location.history
  context.time
project
  project.status
  project.goals
  project.technical
knowledge
  knowledge.fact
  knowledge.opinion
event
  event.past
  event.planned
```

The LLM can freely create new leaf tags under existing parents at ingestion time. New root-level categories are gated behind the consolidation job.

### 7.2 In-Process Tag Cache

```python
class TagCache:
    """
    Per-process in-memory cache for the tag tree.
    Invalidated via Postgres LISTEN/NOTIFY on channel 'tag_tree_updated'.
    Fallback: expires after TTL regardless (handles missed NOTIFYs).
    """
    def __init__(self, ttl_seconds: int = 60):
        self._tree: Optional[TagTree] = None
        self._loaded_at: Optional[datetime] = None
        self._ttl = timedelta(seconds=ttl_seconds)
        self._lock = asyncio.Lock()
        self._loader: Optional[Callable] = None

    def set_loader(self, loader: Callable) -> None:
        """Set the async function called when cache needs refreshing."""
        self._loader = loader

    async def get_tree(self) -> TagTree:
        async with self._lock:
            if self._is_stale() and self._loader:
                self._tree = await self._loader()
                self._loaded_at = datetime.now(timezone.utc)
        return self._tree

    def invalidate(self) -> None:
        """Called by Postgres NOTIFY listener and by tag write operations."""
        self._tree = None
        self._loaded_at = None

    def _is_stale(self) -> bool:
        if self._tree is None or self._loaded_at is None:
            return True
        return datetime.now(timezone.utc) - self._loaded_at > self._ttl
```

Wired up at startup:
```python
state.tag_cache = TagCache(ttl_seconds=settings.tags.cache_ttl_seconds)
state.tag_cache.set_loader(state.postgres.load_full_tag_tree)

# Background listener invalidates the cache on any tag_nodes change
notify_task = asyncio.create_task(
    state.postgres.listen_for_notifications("tag_tree_updated", state.tag_cache.invalidate)
)
```

Postgres `NOTIFY` is sent by a trigger on `tag_nodes` insert/update. Each worker process has a background listener coroutine that calls `cache.invalidate()` on notification. This keeps all workers in a pod cache-consistent within milliseconds of a tag write.

### 7.3 Tag Consolidation (Nightly Job)

Four operations run nightly:

**Merge near-duplicate leaves** — find tags with embedding cosine similarity > 0.92 and same parent; confirm via LLM; reassign all memories to canonical tag; mark deprecated tag.

**Split overloaded tags** — if a leaf has > 150 memories and HDBSCAN clustering finds 2+ distinct semantic groups, propose a split to the LLM; retain original as parent; assign each memory to its new child tag.

**Prune empty tags** — tags with 0 memories and no children, older than 30 days, are marked deprecated and excluded from the ingestion vocabulary.

**Generate reflections** — when cumulative importance of recent memories exceeds 150, generate `memory_type="reflection"` records that synthesize patterns across related memories.

---

## 8. Temporal System

### 8.1 Bi-Temporal Records

| Field | Meaning |
|---|---|
| `t_valid_start` | When the fact became true in the world |
| `t_valid_end` | When the fact stopped being true (NULL = still valid) |
| `t_system_created` | When MemoryWeave first recorded this |
| `t_system_invalidated` | When MemoryWeave stopped treating it as current |

Default retrieval filters to world-valid facts (`t_valid_end IS NULL`). Point-in-time queries retrieve historical states using a `valid_at` filter.

### 8.2 Contradiction Resolution Strategies

```python
class ContradictionStrategy(Enum):
    INVALIDATE_OLD = "invalidate_old"    # Default: new fact wins, old archived
    FLAG_CONFLICT  = "flag_conflict"     # Store both, mark for review
    KEEP_BOTH      = "keep_both"         # Both valid with different time windows
```

With `INVALIDATE_OLD` (default): when "I moved to Boston" contradicts "lives in New York":
- `old_fact.t_valid_end` = `new_fact.t_valid_start`
- `old_fact.superseded_by` = `new_fact.id`
- `new_fact.contradicts` = [old_fact.id]

The old fact remains fully queryable via point-in-time retrieval.

---

## 9. FastAPI Endpoint Reference

```
# Ingestion
POST   /api/v1/ingest/turn              Log + queue a conversation turn
POST   /api/v1/ingest/batch             Batch ingest multiple turns
GET    /api/v1/ingest/job/{job_id}      Check ingestion job status

# Retrieval
POST   /api/v1/retrieve                 Hybrid retrieval with optional reranking
POST   /api/v1/retrieve/similar         Find memories similar to a given memory ID
GET    /api/v1/retrieve/context/{uid}   Get formatted context string for agent prompt

# Memories
GET    /api/v1/memories                 List memories (paginated, filterable)
GET    /api/v1/memories/{id}            Get a specific memory
PATCH  /api/v1/memories/{id}            Update content, importance, or tags
DELETE /api/v1/memories/{id}            Soft-invalidate a memory
GET    /api/v1/memories/{id}/history    Get full temporal history (all versions)

# Tags
GET    /api/v1/tags                     Full tag tree
GET    /api/v1/tags/{path}              Tag node, children, and memory count
POST   /api/v1/tags                     Create a tag (admin)
PATCH  /api/v1/tags/{path}              Update description
GET    /api/v1/tags/search              Semantic search over tag descriptions

# Admin
POST   /api/v1/admin/consolidate        Trigger consolidation manually
GET    /api/v1/admin/consolidate/status Last and current consolidation run
GET    /api/v1/admin/stats/{user_id}    Memory stats for a user
DELETE /api/v1/admin/user/{user_id}     Full data deletion (GDPR)

# Health
GET    /health                          Liveness probe
GET    /ready                           Readiness probe
GET    /metrics                         Prometheus metrics

# UI (static files — Stage 3)
GET    /ui/*                            React SPA (served via StaticFiles)
```


---

## 9b. MCP Server (Stage 2)

The MCP server is the primary integration interface for LLM hosts. It runs as a separate process using **stdio transport** — the host spawns MemoryWeave's MCP process and communicates over stdin/stdout. Any MCP-compatible host (Claude Desktop, N8n MCP node, Cursor, OpenClaw, custom agents) connects identically.

### 9b.1 Tools

Eight tools are exposed. All require `user_id` as the first parameter for multi-user isolation.

**`memory_retrieve`** — the primary retrieval tool. Called before the agent responds to give it relevant context.

```json
{
  "name": "memory_retrieve",
  "description": "Search long-term memory for context relevant to the current query. Call this before responding to any substantive question about the user.",
  "inputSchema": {
    "type": "object",
    "required": ["user_id", "query"],
    "properties": {
      "user_id": { "type": "string" },
      "query": { "type": "string", "description": "Natural language search query" },
      "top_k": { "type": "integer", "default": 10 },
      "tags": { "type": "array", "items": { "type": "string" }, "description": "Filter to memories under these tag paths" },
      "include_invalid": { "type": "boolean", "default": false }
    }
  }
}
```

Returns a `context_block` string ready for injection into the system prompt, plus the raw memory records with scores.

**`memory_store`** — stores a new fact explicitly. Used when the user shares something worth remembering mid-conversation.

```json
{
  "name": "memory_store",
  "description": "Store a new fact in long-term memory. Use when the user shares something that should be remembered across conversations.",
  "inputSchema": {
    "required": ["user_id", "content"],
    "properties": {
      "user_id": { "type": "string" },
      "content": { "type": "string", "description": "The fact to store, fully resolved (no pronouns, no relative dates)" },
      "importance": { "type": "number", "minimum": 0, "maximum": 1, "default": 0.5 },
      "tags": { "type": "array", "items": { "type": "string" }, "description": "Optional tags — if omitted, pipeline assigns them automatically" }
    }
  }
}
```

**`memory_context`** — returns a pre-formatted context block for session start injection. Retrieves pinned memories plus recent high-importance memories regardless of query.

```json
{
  "name": "memory_context",
  "description": "Get a formatted context block for injecting into a system prompt at session start. Returns pinned memories and recent high-importance facts.",
  "inputSchema": {
    "required": ["user_id"],
    "properties": {
      "user_id": { "type": "string" },
      "max_tokens": { "type": "integer", "default": 1500 }
    }
  }
}
```

**`memory_get`** — fetches a specific memory by ID, including its temporal history. Used for follow-up reads after `memory_retrieve` returns IDs.

```json
{
  "name": "memory_get",
  "description": "Fetch a specific memory by ID, including its full temporal history (previous versions and what it superseded).",
  "inputSchema": {
    "required": ["memory_id"],
    "properties": {
      "memory_id": { "type": "string", "description": "UUID of the memory" },
      "include_history": { "type": "boolean", "default": false }
    }
  }
}
```

**`memory_search_tags`** — semantic search over the tag tree. Useful when the agent wants to know what categories of memory exist before deciding what to retrieve.

```json
{
  "name": "memory_search_tags",
  "description": "Search the tag hierarchy by description. Returns matching tag paths and their memory counts.",
  "inputSchema": {
    "required": ["query"],
    "properties": {
      "query": { "type": "string" },
      "include_deprecated": { "type": "boolean", "default": false }
    }
  }
}
```

**`tag_create`** — creates a new tag node. The host LLM can call this when a user asks it to reorganize their memory taxonomy.

```json
{
  "name": "tag_create",
  "description": "Create a new tag in the hierarchy. The parent tag must already exist. Max depth is 5 levels.",
  "inputSchema": {
    "required": ["path", "description"],
    "properties": {
      "path": { "type": "string", "description": "Full dot-notation path, e.g. person.preferences.music" },
      "description": { "type": "string", "description": "What kinds of memories belong under this tag" }
    }
  }
}
```

**`tag_merge`** — deprecates one tag and reassigns all its memories to another. Used for consolidation the user requests explicitly.

```json
{
  "name": "tag_merge",
  "description": "Merge one tag into another. All memories tagged with source_path are re-tagged with target_path. source_path is then deprecated.",
  "inputSchema": {
    "required": ["source_path", "target_path"],
    "properties": {
      "source_path": { "type": "string" },
      "target_path": { "type": "string" }
    }
  }
}
```

**`tag_rename`** — updates a tag's label and description. Does not change the path (which would require updating all child paths and all memory tag arrays — use `tag_merge` to consolidate instead).

```json
{
  "name": "tag_rename",
  "description": "Update a tag's description. Note: this does not change the path, only the description.",
  "inputSchema": {
    "required": ["path", "description"],
    "properties": {
      "path": { "type": "string" },
      "description": { "type": "string" }
    }
  }
}
```

### 9b.2 Transport and Process Model

The MCP server runs as a separate process from the FastAPI service. It connects to the same Postgres and Qdrant instances. Both processes can run in the same container or as separate containers — the MCP server has no HTTP port of its own.

```
Host (Claude / N8n / Cursor)
  │  spawns process
  ▼
python -m memoryweave.mcp.server
  │  reads MEMORYWEAVE_* env vars
  │  connects to Postgres + Qdrant
  │  instantiates IngestionService + RetrievalService
  │  serves MCP protocol over stdin/stdout
```

Claude Desktop config (`~/.claude/claude_desktop_config.json`):
```json
{
  "mcpServers": {
    "memoryweave": {
      "command": "python",
      "args": ["-m", "memoryweave.mcp.server"],
      "env": {
        "MEMORYWEAVE_STORAGE__POSTGRES__DSN": "postgresql://mw:mwpassword@localhost:5433/memoryweave",
        "MEMORYWEAVE_STORAGE__QDRANT__URL": "http://localhost:6333",
        "MEMORYWEAVE_PIPELINE_LLM__MODEL": "ollama/llama3.2:3b",
        "MEMORYWEAVE_EMBEDDING__BASE_URL": "http://localhost:11434/v1"
      }
    }
  }
}
```

### 9b.3 System Prompt Guidance

Paste this into the agent's system prompt. The key is framing retrieval as the agent's *own interest* in giving good answers, not as a rule to follow — this is more reliable than "you must call this before every response."

```
You have access to a long-term memory system through the memoryweave MCP tools.

Before responding to any substantive question, call memory_retrieve to check
for relevant context about this user or topic. You will give much better answers
when you know the user's history, preferences, and prior decisions.

During conversation, if the user shares something worth remembering (a preference,
a fact about themselves, a decision made, a goal), call memory_store to preserve it.
Resolve all pronouns and relative dates before storing ("John moved to Boston" not
"he moved there").

You can also manage the memory taxonomy if the user asks:
- memory_search_tags — see what categories of memory exist
- tag_create — create new categories
- tag_merge — consolidate duplicate or overlapping categories
```

### 9b.4 On Reliability

The "call before responding" pattern cannot be enforced — the model decides when to call tools. In practice this works well because:

- The framing ("you will give much better answers") aligns with the model's goal rather than fighting it
- `memory_context` at session start guarantees pinned memories and recent high-importance facts are always in context regardless of tool call behavior
- The ingestion pipeline runs asynchronously after every turn regardless, so even if the model forgets to call `memory_store`, the turn is still queued for extraction

For guaranteed pre-response retrieval, some hosts support tool injection (automatically calling a tool and inserting its result before the first assistant turn). If your host supports this, configure it to call `memory_context` at session start.

### 9b.5 Integration Patterns

There are two fundamentally different ways an AI host can use MemoryWeave. Both are supported and both are valid — the right choice depends on what the host allows.

---

#### Pattern A — Middleware / Orchestration (reliable, host-controlled)

The orchestration layer — not the AI — drives all memory calls. The AI never decides whether to remember or retrieve; it just receives pre-injected context and generates a response.

```
User message
  │
  ▼
Orchestration layer
  ├─ POST /api/v1/ingest/turn   (fire and forget — always)
  ├─ POST /api/v1/retrieve      (get relevant context)
  └─ Inject context into system prompt
         │
         ▼
      LLM generates response
         │
         ▼
Orchestration layer
  └─ POST /api/v1/ingest/turn   (assistant turn, fire and forget)
```

**When to use:** N8n, LangChain, custom agent loops, any framework where you control the full request/response cycle.

**Guarantee:** Every turn is ingested. Every response is grounded in retrieved memory. The model cannot skip steps.

**REST endpoints used directly** — no MCP needed for this pattern.

---

#### Pattern B — MCP Native (model-driven, host-agnostic)

The AI host spawns the MCP server and the model calls tools on its own judgment, guided by tool descriptions and system prompt instructions. Used by Claude Desktop, Claude Code, Cursor, and any other MCP-compatible host.

```
Session start
  └─ Model calls memory_context(user_id)  →  pinned + recent facts injected

During conversation
  ├─ Model calls memory_retrieve(user_id, query)  →  relevant context before responding
  └─ Model calls memory_store(user_id, content)   →  when user shares something notable

Background (always, regardless of model behavior)
  └─ remember_turn called per turn  →  full passive ingestion pipeline
```

**When to use:** Claude Desktop, Claude Code, Cursor, ChatGPT (when MCP support ships), any MCP host.

**Reliability strategy:** Tool descriptions and system prompt framing do most of the work. `memory_context` at session start is the safety net — it guarantees high-importance facts are in context even if the model skips `memory_retrieve` calls.

---

#### The `remember_turn` tool

This tool bridges both patterns. It ingests a raw conversation turn exactly like the REST `ingest/turn` endpoint — the pipeline LLM then decides what to extract, tag, and store. The model does not need to decide what is worth remembering; it just calls `remember_turn` with every user and assistant message.

```json
{
  "name": "remember_turn",
  "description": "Record a conversation turn for long-term memory extraction. Call this for every user message and every assistant response — the memory system handles filtering and extraction automatically. Do not pre-filter; let the system decide what is worth storing.",
  "inputSchema": {
    "required": ["user_id", "session_id", "turn_index", "role", "content"],
    "properties": {
      "user_id":    { "type": "string" },
      "session_id": { "type": "string" },
      "turn_index": { "type": "integer" },
      "role":       { "type": "string", "enum": ["user", "assistant", "system"] },
      "content":    { "type": "string" }
    }
  }
}
```

The description is intentionally explicit: "call this for every turn" removes the model's discretion and makes it behave more like Pattern A even in an MCP context.

---

#### Tool description philosophy

The reliability of Pattern B depends heavily on how tool descriptions are written. Principles applied throughout MemoryWeave's MCP tool definitions:

- **State when, not just what.** "Call this before responding to any substantive question" is more reliable than "Retrieves memories."
- **Remove discretion for routine calls.** `remember_turn` says "call this for every turn" rather than "call when something seems worth remembering." Discretion invites skipping.
- **Align with the model's goal.** "You will give much better answers when you know the user's history" works better than "you must call this tool." Models follow instructions more consistently when framed as self-interest.
- **Low-friction paths win.** `memory_context` (one call, formatted output ready for injection) gets used more reliably than `memory_retrieve` + manual formatting.

---

### 9b.6 Host-Specific Setup

#### Claude Desktop / Claude Code

Both use the same MCP config file. The MCP server runs as a subprocess over stdio.

`~/.claude/claude_desktop_config.json` (Desktop) or project-level `.mcp.json` (Claude Code):
```json
{
  "mcpServers": {
    "memoryweave": {
      "command": "python",
      "args": ["-m", "memoryweave.mcp.server"],
      "env": {
        "MEMORYWEAVE_STORAGE__POSTGRES__DSN": "postgresql://mw:mwpassword@localhost:5433/memoryweave",
        "MEMORYWEAVE_STORAGE__QDRANT__URL": "http://localhost:6333",
        "MEMORYWEAVE_PIPELINE_LLM__MODEL": "ollama/llama3.1:8b",
        "MEMORYWEAVE_EMBEDDING__BASE_URL": "http://localhost:11434/v1"
      }
    }
  }
}
```

Add the system prompt from §9b.3 to your Claude project instructions (Desktop) or `CLAUDE.md` (Claude Code).

For Claude Code specifically: add `remember_turn` calls at the start and end of each agent turn in the CLAUDE.md instructions so memory is captured even during agentic tasks.

#### Cursor

Add to Cursor's MCP settings (`Cursor Settings → MCP`):
```json
{
  "memoryweave": {
    "command": "python",
    "args": ["-m", "memoryweave.mcp.server"],
    "env": {
      "MEMORYWEAVE_STORAGE__POSTGRES__DSN": "postgresql://mw:mwpassword@localhost:5433/memoryweave",
      "MEMORYWEAVE_STORAGE__QDRANT__URL": "http://localhost:6333"
    }
  }
}
```

Add the system prompt from §9b.3 to `.cursorrules` or the Cursor system prompt field.

#### N8n

Use Pattern A (middleware) via N8n HTTP Request nodes — no MCP needed. Alternatively, when N8n's MCP node is available, point it at the MemoryWeave MCP server URL.

Recommended N8n workflow structure:
```
Trigger (chat message)
  → HTTP POST /api/v1/ingest/turn      (user turn — fire and forget via async node)
  → HTTP POST /api/v1/retrieve         (get context)
  → Set node (inject context_block into system prompt)
  → LLM node (generate response)
  → HTTP POST /api/v1/ingest/turn      (assistant turn — fire and forget)
  → Return response to user
```

#### ChatGPT / OpenAI Assistants

MCP support is not yet available in ChatGPT at time of writing. Use Pattern A via the REST API if orchestrating with the OpenAI API directly. Watch for MCP support announcements — when available, the setup will mirror Claude Desktop above.

---

## 10. Configuration

All settings are environment-variable driven using the prefix `MEMORYWEAVE_` with double-underscores for nesting. No config file is required.

```bash
# ── Pipeline LLM (LiteLLM model string) ──────────────────────────────────────
MEMORYWEAVE_PIPELINE_LLM__MODEL=ollama/llama3.2:3b
MEMORYWEAVE_PIPELINE_LLM__API_BASE=http://ollama:11434   # omit for cloud providers
MEMORYWEAVE_PIPELINE_LLM__API_KEY=                       # omit for Ollama
MEMORYWEAVE_PIPELINE_LLM__TIMEOUT_SECONDS=60
MEMORYWEAVE_PIPELINE_LLM__TEMPERATURE=0.1

# ── Embedding model ───────────────────────────────────────────────────────────
MEMORYWEAVE_EMBEDDING__PROVIDER=openai_compat            # or sentence_transformers
MEMORYWEAVE_EMBEDDING__BASE_URL=http://ollama:11434/v1
MEMORYWEAVE_EMBEDDING__API_KEY=none
MEMORYWEAVE_EMBEDDING__MODEL=nomic-embed-text
MEMORYWEAVE_EMBEDDING__DIMENSION=768
MEMORYWEAVE_EMBEDDING__BATCH_SIZE=32

# ── Storage ───────────────────────────────────────────────────────────────────
MEMORYWEAVE_STORAGE__POSTGRES__DSN=postgresql://mw:mwpassword@postgres:5432/memoryweave
MEMORYWEAVE_STORAGE__POSTGRES__POOL_SIZE=10
MEMORYWEAVE_STORAGE__QDRANT__URL=http://qdrant:6333
MEMORYWEAVE_STORAGE__QDRANT__API_KEY=                    # omit for local Qdrant
MEMORYWEAVE_STORAGE__QDRANT__COLLECTION_PREFIX=mw_

# ── Reranker ──────────────────────────────────────────────────────────────────
MEMORYWEAVE_RERANKER__ENABLED=true
MEMORYWEAVE_RERANKER__MODEL=cross-encoder/ms-marco-MiniLM-L-6-v2
MEMORYWEAVE_RERANKER__DEVICE=cpu

# ── Ingestion ─────────────────────────────────────────────────────────────────
MEMORYWEAVE_INGESTION__ENTROPY_THRESHOLD=0.35
MEMORYWEAVE_INGESTION__MAX_FACTS_PER_TURN=10
MEMORYWEAVE_INGESTION__CONTRADICTION_STRATEGY=invalidate_old  # or flag_conflict, keep_both
MEMORYWEAVE_INGESTION__ASYNC_WORKERS=4
MEMORYWEAVE_INGESTION__QUEUE_POLL_INTERVAL_MS=500

# ── Retrieval ─────────────────────────────────────────────────────────────────
MEMORYWEAVE_RETRIEVAL__DEFAULT_TOP_K=10
MEMORYWEAVE_RETRIEVAL__RECALL_CANDIDATES=20
MEMORYWEAVE_RETRIEVAL__TEMPORAL_DECAY_FACTOR=0.999       # per-hour, half-life ~29 days
MEMORYWEAVE_RETRIEVAL__RERANK_BY_DEFAULT=true
MEMORYWEAVE_RETRIEVAL__MMR_ENABLED=true
MEMORYWEAVE_RETRIEVAL__MMR_LAMBDA=0.7                    # 0=diversity, 1=relevance

# ── Tags ──────────────────────────────────────────────────────────────────────
MEMORYWEAVE_TAGS__MAX_DEPTH=5
MEMORYWEAVE_TAGS__CACHE_TTL_SECONDS=60
MEMORYWEAVE_TAGS__SPLIT_THRESHOLD=150
MEMORYWEAVE_TAGS__MERGE_SIMILARITY_THRESHOLD=0.92
MEMORYWEAVE_TAGS__CONSOLIDATION_CRON=0 3 * * *
MEMORYWEAVE_TAGS__REFLECTION_IMPORTANCE_THRESHOLD=150

# ── Auth ──────────────────────────────────────────────────────────────────────
MEMORYWEAVE_AUTH__MODE=none                              # or api_key
MEMORYWEAVE_AUTH__API_KEYS=your-key-here                 # comma-separated if multiple

# ── Logging ───────────────────────────────────────────────────────────────────
MEMORYWEAVE_LOGGING__LEVEL=INFO
MEMORYWEAVE_LOGGING__FORMAT=text                         # or json
MEMORYWEAVE_LOGGING__TRACE_LLM_CALLS=false               # logs full prompts — verbose, may contain PII
```

The Pydantic settings model (`config.py`) maps all of the above to typed Python objects with validation. The `Settings` class is instantiated once at startup and passed via dependency injection.
---

## 11. Project Structure

Structure as actually built in Stage 1. Stages 2–4 additions shown in comments.

```
memoryweave/
├── src/memoryweave/
│   ├── __init__.py
│   ├── main.py              FastAPI app — all routes inline (Stage 1)
│   ├── config.py            Pydantic settings (env-var driven, LiteLLM model string)
│   ├── models.py            All Pydantic data models in one file
│   ├── migrations.py        Direct asyncpg migration runner (no alembic CLI needed)
│   │
│   ├── llm/
│   │   ├── __init__.py
│   │   └── pipeline.py      PipelineLLMProvider (LiteLLM wrapper, JSON retry logic)
│   │
│   ├── processing/
│   │   ├── __init__.py
│   │   ├── embedding.py     EmbeddingProvider ABC + OpenAICompat + SentenceTransformer
│   │   ├── sparse.py        BM25SparseEncoder + entropy_score()
│   │   ├── reranker.py      CrossEncoderReranker + apply_mmr() (MMR diversity)
│   │   └── prompts.py       All LLM prompt templates
│   │
│   ├── storage/
│   │   ├── __init__.py
│   │   ├── postgres.py      Full Postgres layer: memories, tags, jobs, locks, NOTIFY
│   │   ├── qdrant.py        Qdrant: collection setup, upsert, hybrid search
│   │   └── tag_cache.py     In-process TTL cache + LISTEN/NOTIFY invalidation
│   │
│   ├── services/
│   │   ├── __init__.py
│   │   ├── ingestion.py     5-stage pipeline (entropy→extract→contradict→tag→embed+store)
│   │   └── retrieval.py     Hybrid search → decay → rerank → MMR → context format
│   │
│   ├── jobs/
│   │   ├── __init__.py
│   │   └── worker.py        IngestionWorker (SKIP LOCKED) + periodic_qdrant_resync()
│   │
│   └── mcp/                 ← Stage 2
│       ├── __init__.py
│       └── server.py        MCP server (stdio transport, 8 tools)
│
├── migrations/
│   ├── __init__.py
│   └── versions/
│       └── 001_initial_schema.py   Full DDL — all tables, indexes, triggers
│
├── ui/                      ← Stage 3 (React + Vite, served as static files)
│
├── tests/
│   ├── __init__.py
│   ├── conftest.py          Shared fixtures, integration test gating
│   ├── unit/
│   │   ├── test_entropy.py  15 tests — entropy scoring
│   │   ├── test_sparse.py   10 tests — BM25 encoding
│   │   ├── test_mmr.py      11 tests — MMR + Jaccard similarity
│   │   └── test_tags.py     9 tests — tag tree formatting + cache
│   ├── integration/
│   │   └── test_pipeline.py 9 tests — full ingest + retrieve (needs live stack)
│   └── fixtures/
│       ├── stub_llm.py      StubLLMProvider — deterministic, no LLM needed
│       └── llm_responses.json  Fixture responses keyed by content
│
├── deploy/
│   ├── postgres-init/
│   │   └── 01-extensions.sql   uuid-ossp + pg_trgm
│   └── helm/                ← Stage 4
│
├── docker-compose.yml       Postgres + Qdrant + optional Ollama profile
├── Dockerfile               Two-stage Python build (no UI stage until Stage 3)
├── .env.example             All env vars documented
├── pyproject.toml
└── README.md
```
---

## 12. Dockerfile

Stage 1 uses a two-stage Python build. Stage 3 will add a Node build stage for the React UI. Stage 4 will bake the UI into the production image.

```dockerfile
# ── Stage 1: Python dependencies ─────────────────────────────
FROM python:3.12-slim AS python-deps

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential curl \
    && rm -rf /var/lib/apt/lists/*

RUN pip install uv

WORKDIR /app
COPY pyproject.toml uv.lock* ./
RUN uv sync --frozen --no-dev 2>/dev/null || uv sync --no-dev

# Bake cross-encoder into the image (~80MB) — avoids cold-start latency
RUN uv run python -c "
from sentence_transformers import CrossEncoder
CrossEncoder('cross-encoder/ms-marco-MiniLM-L-6-v2')
"

# Download spaCy model for NER (entropy scoring)
RUN uv run python -m spacy download en_core_web_sm

# ── Stage 2: Runtime ──────────────────────────────────────────
FROM python:3.12-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=python-deps /app/.venv ./.venv
COPY --from=python-deps /root/.cache/huggingface /root/.cache/huggingface

COPY src/ ./src/
COPY migrations/ ./migrations/

RUN useradd -m -u 1000 memoryweave && chown -R memoryweave /app
USER memoryweave

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD curl -f http://localhost:8000/health || exit 1

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"

# Single worker — background async tasks (ingestion workers, resync task,
# NOTIFY listener) run inside this process. Multiple uvicorn workers would
# each spawn their own task set and compete on the job queue.
CMD ["uvicorn", "memoryweave.main:app", \
     "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--loop", "uvloop"]
```

The docker-compose dev override adds `--reload` for live code reloading:

```yaml
# in docker-compose.yml (dev)
command: ["uvicorn", "memoryweave.main:app",
          "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--reload"]
volumes:
  - ./src:/app/src
```
---

## 13. Docker Compose (Dev/Test)

Two backing stores only: Postgres and Qdrant. No Redis.

```yaml
# deploy/docker-compose.yml

services:

  # ── MemoryWeave API ─────────────────────────────────────────
  memoryweave:
    build:
      context: ..
      dockerfile: Dockerfile
    ports:
      - "8000:8000"
    environment:
      MEMORYWEAVE_STORAGE__QDRANT__URL: http://qdrant:6333
      MEMORYWEAVE_STORAGE__POSTGRES__DSN: postgresql://mw:mwpassword@postgres:5432/memoryweave
      MEMORYWEAVE_PIPELINE_LLM__MODEL: ollama/llama3.2:3b
      MEMORYWEAVE_PIPELINE_LLM__API_BASE: http://ollama:11434
            MEMORYWEAVE_EMBEDDING__BASE_URL: http://ollama:11434/v1
      MEMORYWEAVE_EMBEDDING__MODEL: nomic-embed-text
      MEMORYWEAVE_EMBEDDING__DIMENSION: "768"
      MEMORYWEAVE_AUTH__MODE: none
      MEMORYWEAVE_LOGGING__LEVEL: DEBUG
      MEMORYWEAVE_LOGGING__TRACE_LLM_CALLS: "true"
    depends_on:
      postgres:
        condition: service_healthy
      qdrant:
        condition: service_healthy
    volumes:
      - ../src:/app/src          # Python live reload
    restart: unless-stopped

  # ── UI Dev Server (Vite HMR) ────────────────────────────────
  # Only needed during frontend development.
  # In production the built UI is served by memoryweave itself.
  # Usage: docker compose --profile ui-dev up
  ui-dev:
    profiles: [ui-dev]
    image: node:22-slim
    working_dir: /app
    command: npm run dev -- --host
    ports:
      - "5173:5173"
    volumes:
      - ../ui:/app
      - /app/node_modules
    environment:
      VITE_API_BASE: http://localhost:8000
    depends_on:
      - memoryweave

  # ── PostgreSQL (dedicated, plain image) ─────────────────────
  postgres:
    image: postgres:16
    environment:
      POSTGRES_USER: mw
      POSTGRES_PASSWORD: mwpassword
      POSTGRES_DB: memoryweave
    ports:
      - "5433:5432"              # Non-standard host port avoids conflicts
    volumes:
      - postgres_data:/var/lib/postgresql/data
      - ./postgres-init:/docker-entrypoint-initdb.d
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U mw -d memoryweave"]
      interval: 5s
      timeout: 5s
      retries: 10
    restart: unless-stopped

  # ── Qdrant ──────────────────────────────────────────────────
  qdrant:
    image: qdrant/qdrant:v1.13.1
    ports:
      - "6333:6333"
      - "6334:6334"
    volumes:
      - qdrant_data:/qdrant/storage
    healthcheck:
      test: ["CMD-SHELL", "curl -sf http://localhost:6333/healthz || exit 1"]
      interval: 10s
      timeout: 5s
      retries: 5
    restart: unless-stopped

  # ── Ollama (optional local LLM) ─────────────────────────────
  # Usage: docker compose --profile llm up
  # First-time model pull:
  #   docker compose --profile llm exec ollama ollama pull llama3.2:3b
  #   docker compose --profile llm exec ollama ollama pull nomic-embed-text
  ollama:
    profiles: [llm]
    image: ollama/ollama:latest
    ports:
      - "11434:11434"
    volumes:
      - ollama_data:/root/.ollama
    restart: unless-stopped

volumes:
  postgres_data:
  qdrant_data:
  ollama_data:
```

### Postgres Init Scripts

The plain `postgres:16` image runs scripts in `/docker-entrypoint-initdb.d` on first initialisation:

```sql
-- deploy/postgres-init/01-extensions.sql
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";
-- Note: pgvector is NOT needed — all vector operations go through Qdrant.
```

### Test Compose Override

```yaml
# deploy/docker-compose.test.yml
# Override LLM provider to test mode. Extend with:
# docker compose -f docker-compose.yml -f docker-compose.test.yml up
services:
  memoryweave:
    environment:
      MEMORYWEAVE_PIPELINE_LLM__MODEL: ollama/llama3.2:3b
      MEMORYWEAVE_RERANKER__ENABLED: "false"
      MEMORYWEAVE_LOGGING__LEVEL: WARNING
      MEMORYWEAVE_AUTH__MODE: none
```

---

## 14. PostgreSQL Schema

### 14.1 Core Tables

```sql
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";

-- ─────────────────────────────────────────────────────────────
-- Episodic log: raw conversation turns, ground truth
-- ─────────────────────────────────────────────────────────────
CREATE TABLE episodic_log (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id         TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    turn_index      INTEGER NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content         TEXT NOT NULL,
    timestamp       TIMESTAMPTZ NOT NULL,
    entropy_score   FLOAT NOT NULL DEFAULT 0.0,
    importance_flag BOOLEAN NOT NULL DEFAULT FALSE,
    processed       BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, session_id, turn_index)
);

CREATE INDEX idx_episodic_user_session ON episodic_log (user_id, session_id);
CREATE INDEX idx_episodic_pending      ON episodic_log (processed, importance_flag)
    WHERE processed = FALSE AND importance_flag = TRUE;

-- ─────────────────────────────────────────────────────────────
-- Tag ontology
-- ─────────────────────────────────────────────────────────────
CREATE TABLE tag_nodes (
    id                      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    path                    TEXT NOT NULL UNIQUE,
    label                   TEXT NOT NULL,
    parent_path             TEXT REFERENCES tag_nodes(path) ON DELETE RESTRICT,
    description             TEXT NOT NULL DEFAULT '',
    depth                   INTEGER NOT NULL DEFAULT 0,
    memory_count            INTEGER NOT NULL DEFAULT 0,
    is_deprecated           BOOLEAN NOT NULL DEFAULT FALSE,
    deprecated_replaced_by  TEXT REFERENCES tag_nodes(path),
    split_from              TEXT REFERENCES tag_nodes(path),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_tag_parent     ON tag_nodes (parent_path);
CREATE INDEX idx_tag_active     ON tag_nodes (is_deprecated) WHERE is_deprecated = FALSE;
CREATE INDEX idx_tag_label_trgm ON tag_nodes USING GIN (label gin_trgm_ops);

-- Closure table: efficient subtree queries ("all tags under person.preferences.*")
CREATE TABLE tag_closure (
    ancestor_path   TEXT NOT NULL REFERENCES tag_nodes(path),
    descendant_path TEXT NOT NULL REFERENCES tag_nodes(path),
    depth           INTEGER NOT NULL,
    PRIMARY KEY (ancestor_path, descendant_path)
);

CREATE INDEX idx_closure_ancestor   ON tag_closure (ancestor_path);
CREATE INDEX idx_closure_descendant ON tag_closure (descendant_path);

-- Trigger: populate closure table on tag insert
CREATE OR REPLACE FUNCTION insert_tag_closure() RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO tag_closure (ancestor_path, descendant_path, depth)
    VALUES (NEW.path, NEW.path, 0);
    INSERT INTO tag_closure (ancestor_path, descendant_path, depth)
    SELECT tc.ancestor_path, NEW.path, tc.depth + 1
    FROM tag_closure tc WHERE tc.descendant_path = NEW.parent_path;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_insert_tag_closure
    AFTER INSERT ON tag_nodes
    FOR EACH ROW EXECUTE FUNCTION insert_tag_closure();

-- Trigger: NOTIFY on any tag change (invalidates in-process caches)
CREATE OR REPLACE FUNCTION notify_tag_tree_updated() RETURNS TRIGGER AS $$
BEGIN
    PERFORM pg_notify('tag_tree_updated', '');
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_notify_tag_updated
    AFTER INSERT OR UPDATE ON tag_nodes
    FOR EACH ROW EXECUTE FUNCTION notify_tag_tree_updated();

-- ─────────────────────────────────────────────────────────────
-- Memory records
-- ─────────────────────────────────────────────────────────────
CREATE TABLE memory_records (
    id                      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id                 TEXT NOT NULL,
    session_id              TEXT,
    episodic_log_id         UUID REFERENCES episodic_log(id),

    memory_type             TEXT NOT NULL
                                CHECK (memory_type IN ('episodic', 'semantic', 'reflection')),
    content                 TEXT NOT NULL,
    summary                 TEXT,
    keywords                TEXT[] NOT NULL DEFAULT '{}',

    tags                    TEXT[] NOT NULL DEFAULT '{}',
    tag_confidence          JSONB NOT NULL DEFAULT '{}',

    -- Bi-temporal
    t_valid_start           TIMESTAMPTZ NOT NULL,
    t_valid_end             TIMESTAMPTZ,
    t_system_created        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    t_system_invalidated    TIMESTAMPTZ,
    is_valid                BOOLEAN NOT NULL DEFAULT TRUE,

    -- Scoring
    importance              FLOAT NOT NULL DEFAULT 0.5
                                CHECK (importance BETWEEN 0 AND 1),
    access_count            INTEGER NOT NULL DEFAULT 0,
    last_accessed           TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    -- Provenance
    source_text             TEXT,
    source_memory_ids       UUID[] NOT NULL DEFAULT '{}',
    superseded_by           UUID REFERENCES memory_records(id),
    contradicts             UUID[] NOT NULL DEFAULT '{}',
    contradiction_checked   BOOLEAN NOT NULL DEFAULT FALSE,
    contradiction_strategy  TEXT NOT NULL DEFAULT 'invalidate_old',

    -- Qdrant sync
    qdrant_id               UUID NOT NULL UNIQUE,
    qdrant_synced           BOOLEAN NOT NULL DEFAULT FALSE,

    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_memory_user         ON memory_records (user_id);
CREATE INDEX idx_memory_user_valid   ON memory_records (user_id, is_valid);
CREATE INDEX idx_memory_tags         ON memory_records USING GIN (tags);
CREATE INDEX idx_memory_keywords     ON memory_records USING GIN (keywords);
CREATE INDEX idx_memory_t_valid      ON memory_records (user_id, t_valid_start, t_valid_end);
CREATE INDEX idx_memory_importance   ON memory_records (user_id, importance DESC);
CREATE INDEX idx_memory_unsynced     ON memory_records (qdrant_synced)
    WHERE qdrant_synced = FALSE;

CREATE OR REPLACE FUNCTION sync_memory_flags() RETURNS TRIGGER AS $$
BEGIN
    NEW.is_valid = (NEW.t_valid_end IS NULL AND NEW.t_system_invalidated IS NULL);
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_memory_flags
    BEFORE INSERT OR UPDATE ON memory_records
    FOR EACH ROW EXECUTE FUNCTION sync_memory_flags();

-- ─────────────────────────────────────────────────────────────
-- Ingestion job queue (Postgres-native, SKIP LOCKED)
-- ─────────────────────────────────────────────────────────────
CREATE TABLE ingestion_jobs (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id         TEXT NOT NULL,
    session_id      TEXT,
    priority        INTEGER NOT NULL DEFAULT 2
                        CHECK (priority BETWEEN 1 AND 3),  -- 1=high, 2=normal, 3=low
    status          TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued', 'processing', 'done', 'failed', 'partial')),
    payload         JSONB NOT NULL DEFAULT '{}',
    turns_submitted INTEGER NOT NULL DEFAULT 0,
    turns_processed INTEGER NOT NULL DEFAULT 0,
    facts_extracted INTEGER NOT NULL DEFAULT 0,
    retry_count     INTEGER NOT NULL DEFAULT 0,
    next_retry_at   TIMESTAMPTZ,
    error_message   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at      TIMESTAMPTZ,
    completed_at    TIMESTAMPTZ
);

-- Index for SKIP LOCKED worker polling
CREATE INDEX idx_job_queue ON ingestion_jobs (priority, created_at)
    WHERE status = 'queued';

-- ─────────────────────────────────────────────────────────────
-- BM25 IDF table (updated by consolidation job)
-- ─────────────────────────────────────────────────────────────
CREATE TABLE bm25_idf (
    token_hash      BIGINT PRIMARY KEY,
    token           TEXT NOT NULL,
    doc_frequency   INTEGER NOT NULL DEFAULT 1,
    idf_score       FLOAT NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ─────────────────────────────────────────────────────────────
-- Consolidation run log
-- ─────────────────────────────────────────────────────────────
CREATE TABLE consolidation_runs (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    triggered_by        TEXT NOT NULL DEFAULT 'cron',
    status              TEXT NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'done', 'failed')),
    tags_merged         INTEGER NOT NULL DEFAULT 0,
    tags_split          INTEGER NOT NULL DEFAULT 0,
    tags_deprecated     INTEGER NOT NULL DEFAULT 0,
    reflections_created INTEGER NOT NULL DEFAULT 0,
    memories_pruned     INTEGER NOT NULL DEFAULT 0,
    error_message       TEXT,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ
);
```

### 14.2 Postgres Job Queue (SKIP LOCKED)

Workers claim jobs atomically without a separate broker:

```python
async def claim_next_job(self) -> Optional[IngestionJob]:
    """
    Atomically claims the next queued job using SKIP LOCKED.
    Returns None if the queue is empty.
    SKIP LOCKED ensures multiple workers never process the same job.
    """
    async with self.pool.acquire() as conn:
        row = await conn.fetchrow("""
            UPDATE ingestion_jobs
            SET status = 'processing', started_at = NOW()
            WHERE id = (
                SELECT id FROM ingestion_jobs
                WHERE status = 'queued'
                  AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                ORDER BY priority ASC, created_at ASC
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            RETURNING *
        """)
        return IngestionJob(**dict(row)) if row else None
```

### 14.3 Postgres Advisory Locks (Dedup)

Before processing a turn, acquire an advisory lock to prevent duplicate processing:

```python
async def with_dedup_lock(self, user_id: str, session_id: str,
                           turn_index: int) -> AsyncContextManager:
    """
    Uses Postgres session-level advisory lock to prevent duplicate
    ingestion of the same conversation turn.
    Lock key is a deterministic hash of (user_id, session_id, turn_index).
    """
    lock_key = mmh3.hash64(f"{user_id}:{session_id}:{turn_index}")[0]
    async with self.pool.acquire() as conn:
        acquired = await conn.fetchval(
            "SELECT pg_try_advisory_lock($1)", lock_key
        )
        if not acquired:
            return  # Already being processed by another worker
        try:
            yield
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", lock_key)
```

---

## 15. Qdrant Collection Setup

```python
async def ensure_collection(self, user_id: str) -> None:
    collection_name = f"mw_memories_{user_id}"
    try:
        await self.client.get_collection(collection_name)
        return
    except UnexpectedResponse:
        pass

    await self.client.create_collection(
        collection_name=collection_name,
        vectors_config={
            "dense": VectorParams(
                size=self.embedding_dimension,
                distance=Distance.COSINE,
                on_disk=True,
                hnsw_config=HnswConfigDiff(m=16, ef_construct=100,
                                            full_scan_threshold=10_000),
            ),
        },
        sparse_vectors_config={
            "sparse": SparseVectorParams(
                index=SparseIndexParams(on_disk=False)
            ),
        },
        quantization_config=ScalarQuantization(
            scalar=ScalarQuantizationConfig(
                type=ScalarType.INT8,
                quantile=0.99,
                always_ram=True,
            )
        ),
    )

    for field, schema_type in [
        ("tags",          PayloadSchemaType.KEYWORD),
        ("memory_type",   PayloadSchemaType.KEYWORD),
        ("is_valid",      PayloadSchemaType.BOOL),
        ("user_id",       PayloadSchemaType.KEYWORD),
        ("t_valid_start", PayloadSchemaType.DATETIME),
        ("t_valid_end",   PayloadSchemaType.DATETIME),
        ("importance",    PayloadSchemaType.FLOAT),
    ]:
        await self.client.create_payload_index(
            collection_name=collection_name,
            field_name=field,
            field_schema=schema_type,
        )
```

---

## 16. Embedding Provider

```python
class EmbeddingProvider(ABC):
    @property
    @abstractmethod
    def dimension(self) -> int: ...

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]


class OpenAICompatEmbeddingProvider(EmbeddingProvider):
    """Works with Ollama (nomic-embed-text), OpenAI, vLLM, or any compatible endpoint."""
    def __init__(self, base_url, model, api_key="none",
                 batch_size=32, dimension=768):
        self._dimension = dimension
        self.batch_size = batch_size
        self.client = AsyncOpenAI(base_url=base_url, api_key=api_key)
        self.model = model

    @property
    def dimension(self): return self._dimension

    async def embed(self, texts):
        results = []
        for batch in chunked(texts, self.batch_size):
            response = await self.client.embeddings.create(
                input=batch, model=self.model)
            for item in response.data:
                vec = item.embedding
                norm = math.sqrt(sum(x*x for x in vec))
                results.append([x / norm for x in vec])
        return results


class SentenceTransformerEmbeddingProvider(EmbeddingProvider):
    """Fully local, air-gapped deployment option."""
    def __init__(self, model_name="BAAI/bge-small-en-v1.5", device="cpu"):
        from sentence_transformers import SentenceTransformer
        self.model = SentenceTransformer(model_name, device=device)
        self._dimension = self.model.get_sentence_embedding_dimension()
        self._executor = ThreadPoolExecutor(max_workers=2)

    @property
    def dimension(self): return self._dimension

    async def embed(self, texts):
        loop = asyncio.get_event_loop()
        vecs = await loop.run_in_executor(
            self._executor,
            lambda: self.model.encode(texts, normalize_embeddings=True,
                                       show_progress_bar=False).tolist()
        )
        return vecs
```

**Recommended models:**

| Deployment | Model | Dimension | RAM |
|---|---|---|---|
| Ollama (recommended) | `nomic-embed-text` | 768 | ~500MB via Ollama |
| Fully local | `BAAI/bge-small-en-v1.5` | 384 | ~130MB |
| Higher accuracy | `BAAI/bge-large-en-v1.5` | 1024 | ~1.3GB |

---

## 17. Job Queue and Worker

### 17.1 Worker Lifecycle

```python
class IngestionWorker:
    """
    Polls the Postgres job queue with SKIP LOCKED.
    Multiple workers run concurrently as asyncio tasks within the FastAPI process.
    """

    async def run(self) -> None:
        while True:
            try:
                job = await self.postgres.claim_next_job()
                if job is None:
                    await asyncio.sleep(
                        self.settings.ingestion.queue_poll_interval_ms / 1000
                    )
                    continue
                await self._process(job)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Worker error", exc_info=e)
                await asyncio.sleep(1)

    async def _process(self, job: IngestionJob) -> None:
        async with self.postgres.with_dedup_lock(
            job.user_id, job.session_id, job.payload.get("turn_index")
        ):
            if await self.postgres.turn_already_processed(job):
                await self.postgres.mark_job_done(job.id, skipped=True)
                return

            try:
                result = await self.ingestion_service.process_turn(job)
                await self.postgres.mark_job_done(job.id, result)

            except LLMTimeoutError:
                # Transient — requeue with backoff
                await self.postgres.requeue_job(job.id,
                    delay_seconds=30 * (2 ** job.retry_count))

            except Exception as e:
                if job.retry_count < 3:
                    await self.postgres.requeue_job(job.id, delay_seconds=60)
                else:
                    await self.postgres.mark_job_failed(job.id, str(e))
                    logger.error("Job failed permanently",
                                 job_id=str(job.id), exc_info=e)
```

### 17.2 Startup Sequence

Startup runs inline in the FastAPI `lifespan` context manager. Migrations use the direct asyncpg runner (`migrations.py`) — no alembic CLI, no psycopg2 dependency.

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()

    # 1. Connect Postgres, run migrations (idempotent asyncpg runner)
    state.postgres = PostgresStore(settings.storage.postgres)
    await state.postgres.connect()
    await run_migrations(settings.storage.postgres.dsn)

    # 2. Load BM25 IDF table from Postgres (if populated by a prior consolidation run)
    idf_table = await state.postgres.load_idf_table()
    state.sparse_encoder.update_idf_table(idf_table)

    # 3. Seed initial tag vocabulary if table is empty
    await state.postgres.seed_initial_tags()

    # 4. Connect Qdrant, ensure collections for all known users
    state.qdrant = QdrantStore(settings.storage.qdrant, state.embedder.dimension)
    await state.qdrant.connect()
    for user_id in await state.postgres.get_distinct_user_ids():
        await state.qdrant.ensure_collection(user_id)

    # 5. Load cross-encoder reranker model into memory
    await state.reranker.load()

    # 6. Wire tag cache loader
    state.tag_cache.set_loader(state.postgres.load_full_tag_tree)

    # 7. Start background tasks
    notify_task = asyncio.create_task(
        state.postgres.listen_for_notifications("tag_tree_updated", state.tag_cache.invalidate)
    )
    resync_task = asyncio.create_task(
        periodic_qdrant_resync(state.postgres, state.qdrant, state.embedder, state.sparse_encoder)
    )
    workers = [
        asyncio.create_task(IngestionWorker(settings.ingestion, state.postgres, state.ingestion_service, i).run())
        for i in range(settings.ingestion.async_workers)
    ]
    yield

    # Shutdown: cancel all background tasks and close connections
    for task in [*workers, resync_task, notify_task]:
        task.cancel()
    await asyncio.gather(*workers, resync_task, notify_task, return_exceptions=True)
    await state.postgres.close()
    await state.qdrant.close()
```

---

## 18. Error Handling and Resilience

### 18.1 Failure Modes

| Failure | Detection | Response |
|---|---|---|
| Qdrant unavailable at ingest | `QdrantException` | Write Postgres only; set `qdrant_synced=False`; re-sync task handles recovery |
| Qdrant unavailable at retrieve | `QdrantException` | Return `503` with `Retry-After: 10` |
| LLM timeout | `asyncio.TimeoutError` | Requeue job with exponential backoff (30s, 60s, 120s); fail permanently after 3 retries |
| LLM invalid JSON | Parse error | Retry once with correction prompt; on second failure, store raw turn as episodic memory |
| Postgres unavailable | `asyncpg` error | Return `503`; readiness probe fails; K8s restarts pod |
| Consolidation job mid-run failure | Unhandled exception | Log; mark run `failed`; next scheduled run retries from scratch (all operations are idempotent) |
| Contradiction check LLM failure | Any exception | Store memory with `contradiction_checked=False`; consolidation job re-checks these in batch |
| Duplicate turn submission | Advisory lock already held | Skip gracefully; return `200` with `skipped=True` |

### 18.2 Qdrant Re-sync

Runs every 5 minutes, processes up to 100 unsynced memories per cycle:

```python
async def periodic_qdrant_resync(deps) -> None:
    while True:
        await asyncio.sleep(300)
        try:
            pending = await deps.postgres.get_unsynced_memories(limit=100)
            for memory in pending:
                try:
                    embedding = await deps.embedder.embed_one(memory.content)
                    sparse = deps.sparse_encoder.encode(memory.content)
                    await deps.qdrant.upsert_memory(memory, embedding, sparse)
                    await deps.postgres.mark_qdrant_synced(memory.id)
                except Exception:
                    pass  # Retry next cycle
        except asyncio.CancelledError:
            break
```

### 18.3 LLM Circuit Breaker

Prevents cascading failures when N8n is down:

```python
class CircuitBreaker:
    def __init__(self, failure_threshold=5, recovery_timeout=60):
        self.failures = 0
        self.state = "closed"
        self.opened_at: Optional[float] = None

    async def call(self, coro):
        if self.state == "open":
            if time.monotonic() - self.opened_at > self.recovery_timeout:
                self.state = "half-open"
            else:
                raise CircuitOpenError("LLM circuit breaker is open")
        try:
            result = await coro
            self.failures = 0
            self.state = "closed"
            return result
        except (LLMTimeoutError, LLMConnectionError):
            self.failures += 1
            if self.failures >= self.failure_threshold:
                self.state = "open"
                self.opened_at = time.monotonic()
            raise
```

---

## 19. Authentication and Security

### 19.1 API Authentication

```python
async def require_auth(
    authorization: Optional[str] = Header(None),
    x_api_key: Optional[str] = Header(None),
    settings: Settings = Depends(get_settings),
) -> str:
    if settings.auth.mode == "none":
        return "anonymous"

    token = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:]
    elif x_api_key:
        token = x_api_key

    if not token or token not in settings.auth.api_keys:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    return token
```

The UI bypasses this check only for `/ui/*` static file paths. All `/api/v1/*` routes require auth even when accessed from the browser UI. The UI reads the API key from `localStorage` (set on first visit via a login screen when `auth.mode != none`).

### 19.2 Multi-User Isolation

Enforced at three independent layers:

1. **API layer:** `user_id` is a required field in all request bodies. It is never inferred from the auth token — tokens are service-level credentials.
2. **Postgres layer:** All queries include `WHERE user_id = $1`. The `PostgresStore` methods accept `user_id` as a required parameter; there is no path to query without it.
3. **Qdrant layer:** Per-user collections (`mw_memories_{user_id}`). The `QdrantStore` constructs the collection name from `user_id` and a mandatory `user_id` payload filter is applied to every query.

### 19.3 GDPR Deletion

```
DELETE /api/v1/admin/user/{user_id}
```

1. Delete Qdrant collection `mw_memories_{user_id}` entirely
2. Delete all rows in `memory_records`, `episodic_log`, `ingestion_jobs` where `user_id = {user_id}`
3. Tag nodes are not deleted (shared vocabulary)
4. Returns counts of deleted records
5. Irreversible — no soft-delete

---

## 20. Observability

### 20.1 Structured Logging

All logs are JSON via `structlog`. Standard fields on every entry:

```json
{
  "timestamp": "2026-03-10T14:22:01.234Z",
  "level": "info",
  "event": "memory_ingested",
  "user_id": "john",
  "job_id": "abc123",
  "facts_extracted": 3,
  "tags": ["person.preferences.food", "context.location.current"],
  "latency_ms": 1240,
  "llm_tokens": 847,
  "service": "memoryweave",
  "version": "0.1.0"
}
```

LLM call tracing (`LOGGING__TRACE_LLM_CALLS=true`) logs full prompts/responses at DEBUG. Off by default — output may contain PII.

### 20.2 Prometheus Metrics

```python
memories_ingested_total = Counter(
    "memoryweave_memories_ingested_total", "Memories written",
    ["user_id", "memory_type"])

retrieval_latency_seconds = Histogram(
    "memoryweave_retrieval_latency_seconds", "Retrieval pipeline latency",
    ["reranked"],
    buckets=[0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0])

ingestion_latency_seconds = Histogram(
    "memoryweave_ingestion_latency_seconds", "Ingestion pipeline latency",
    buckets=[0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0])

job_queue_depth = Gauge(
    "memoryweave_job_queue_depth", "Current Postgres job queue depth",
    ["priority"])

llm_calls_total = Counter(
    "memoryweave_llm_calls_total", "LLM API calls",
    ["operation", "provider"])  # operation: extract|tag|contradict|consolidate|reflect

llm_tokens_total = Counter(
    "memoryweave_llm_tokens_total", "LLM tokens consumed",
    ["operation", "type"])  # type: prompt|completion

tag_operations_total = Counter(
    "memoryweave_tag_operations_total", "Tag tree modifications",
    ["operation"])  # created|merged|split|deprecated

qdrant_unsynced_gauge = Gauge(
    "memoryweave_qdrant_unsynced", "Memories pending Qdrant sync")
```

### 20.3 Health Probes

```python
@app.get("/health")
async def liveness():
    return {"status": "ok", "version": VERSION}

@app.get("/ready")
async def readiness(deps: Dependencies = Depends(get_deps)):
    checks = {}
    ok = True

    try:
        await deps.postgres.execute("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as e:
        checks["postgres"] = f"error: {e}"
        ok = False

    try:
        await deps.qdrant.health_check()
        checks["qdrant"] = "ok"
    except Exception as e:
        checks["qdrant"] = f"error: {e}"
        ok = False

    checks["queue_depth"] = await deps.postgres.job_queue_depth()
    checks["worker_count"] = deps.active_worker_count
    checks["qdrant_unsynced"] = await deps.postgres.unsynced_memory_count()

    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks},
        status_code=200 if ok else 503
    )
```

---

## 21. pyproject.toml

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "memoryweave"
version = "0.1.0"
description = "LLM-agnostic long-term memory service"
requires-python = ">=3.12"

dependencies = [
    # Web framework
    "fastapi>=0.115",
    "uvicorn[standard]>=0.32",
    "uvloop>=0.21",

    # Data validation / settings
    "pydantic>=2.9",
    "pydantic-settings>=2.6",

    # LLM routing — supports Ollama, OpenAI, Anthropic, Gemini, Groq, OpenRouter, etc.
    # Configure with MEMORYWEAVE_PIPELINE_LLM__MODEL=ollama/llama3.2:3b
    "litellm>=1.49",

    # Async HTTP
    "httpx>=0.28",

    # Storage: Postgres (direct asyncpg migrations — no alembic CLI, no sqlalchemy)
    "asyncpg>=0.30",

    # Storage: Qdrant
    "qdrant-client>=1.13",

    # Embeddings + reranking
    "openai>=1.57",               # OpenAI-compat embedding client (Ollama etc.)
    "sentence-transformers>=3.3", # Cross-encoder reranking + local embeddings
    "torch>=2.5",

    # NLP / processing
    "mmh3>=4.1",                  # MurmurHash for BM25 token IDs + advisory lock keys
    "spacy>=3.8",                 # NER for entropy scoring (en_core_web_sm model)

    # Observability
    "structlog>=24.4",

    # Utilities
    "more-itertools>=10.5",       # chunked() for batch embedding
]

[project.optional-dependencies]
dev = [
    "pytest>=8.3",
    "pytest-asyncio>=0.24",
    "pytest-cov>=6.0",
    "httpx>=0.28",
    "ruff>=0.8",
    "mypy>=1.13",
]

# Stage 4 additions (production hardening):
# "prometheus-fastapi-instrumentator>=7.0"
# "prometheus-client>=0.21"
# "scikit-learn>=1.5"   # HDBSCAN clustering for consolidation job
# "tenacity>=9.0"       # Retry logic for consolidation

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]

[tool.ruff]
line-length = 100
target-version = "py312"

[tool.hatch.build.targets.wheel]
packages = ["src/memoryweave"]
```
---

## 22. Helm Chart

### 22.1 Chart.yaml

```yaml
apiVersion: v2
name: memoryweave
description: LLM-agnostic long-term memory service
type: application
version: 0.1.0
appVersion: "0.1.0"

dependencies:
  - name: qdrant
    version: "1.x.x"
    repository: "https://qdrant.github.io/qdrant-helm"
    condition: qdrant.enabled

  - name: postgresql
    version: "16.x.x"
    repository: "https://charts.bitnami.com/bitnami"
    condition: postgresql.enabled
    # Note: we use the Bitnami chart here purely as a Helm packaging mechanism.
    # The chart deploys plain postgres:16 via the image override below.
    # No Bitnami-specific extensions or init scripts are used.
```

Wait — you said plain postgres image, not Bitnami. The Bitnami chart hardcodes some init scripts and sets specific defaults. Instead we'll write our own minimal subchart stub that just deploys a StatefulSet with the plain image. That's cleaner and avoids the Bitnami chart's opinionated defaults.

```yaml
# Revised Chart.yaml — no external Postgres subchart
apiVersion: v2
name: memoryweave
description: LLM-agnostic long-term memory service
type: application
version: 0.1.0
appVersion: "0.1.0"

dependencies:
  - name: qdrant
    version: "1.x.x"
    repository: "https://qdrant.github.io/qdrant-helm"
    condition: qdrant.enabled
```

Postgres and Redis (eliminated) are managed directly via templates in this chart. That gives full control over the image, init scripts, and configuration without a third-party chart injecting opinions.

### 22.2 values.yaml

```yaml
replicaCount: 2

image:
  repository: ghcr.io/yourorg/memoryweave
  pullPolicy: IfNotPresent
  tag: ""  # Defaults to .Chart.AppVersion

service:
  type: ClusterIP
  port: 8000

ingress:
  enabled: false
  className: ""
  annotations: {}
  hosts:
    - host: memoryweave.local
      paths:
        - path: /
          pathType: Prefix
  tls: []

resources:
  requests:
    cpu: 500m
    memory: 768Mi
  limits:
    cpu: 2000m
    memory: 2Gi

autoscaling:
  enabled: true
  minReplicas: 2
  maxReplicas: 8
  targetCPUUtilizationPercentage: 70

modelCache:
  enabled: true
  storageClass: ""
  size: 2Gi

config:
  logLevel: INFO
  traceLlmCalls: false
  ingestionWorkers: 4
  entropyThreshold: "0.35"
  tagCacheTtlSeconds: "60"
  rerankerEnabled: true
  rerankerModel: "cross-encoder/ms-marco-MiniLM-L-6-v2"
  rerankerDevice: cpu
  temporalDecayFactor: "0.999"
  consolidationCron: "0 3 * * *"
  tagSplitThreshold: "150"
  contradictionStrategy: invalidate_old
  queuePollIntervalMs: "500"

  llm:
    provider: n8n
    n8n:
      webhookUrl: ""
      replyBaseUrl: ""
      timeoutSeconds: "30"
    direct:
      baseUrl: ""
      model: "llama3.1:8b"

  embedding:
    provider: openai_compatible
    baseUrl: ""
    model: "nomic-embed-text"
    dimension: "768"
    batchSize: "32"

secrets:
  postgresDsn: ""    # Set via --set or external secret
  qdrantApiKey: ""
  llmAuthToken: ""
  apiKeys: ""        # Comma-separated

# Qdrant subchart
qdrant:
  enabled: true
  replicaCount: 1
  persistence:
    enabled: true
    size: 10Gi

# Dedicated Postgres (managed by this chart, plain postgres:16)
postgres:
  enabled: true
  image: postgres:16
  storage:
    storageClass: ""
    size: 10Gi
  resources:
    requests:
      cpu: 250m
      memory: 256Mi
    limits:
      cpu: 1000m
      memory: 1Gi
  # Connection details used by the app configmap
  database: memoryweave
  user: mw

consolidationJob:
  enabled: true
  successfulJobsHistoryLimit: 3
  failedJobsHistoryLimit: 3
  activeDeadlineSeconds: 3600

podAnnotations:
  prometheus.io/scrape: "true"
  prometheus.io/port: "8000"
  prometheus.io/path: "/metrics"

podSecurityContext:
  runAsNonRoot: true
  runAsUser: 1000

securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: [ALL]

nodeSelector: {}
tolerations: []
affinity: {}
```

### 22.3 templates/postgres-statefulset.yaml

```yaml
{{- if .Values.postgres.enabled }}
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: {{ include "memoryweave.fullname" . }}-postgres
  labels:
    {{- include "memoryweave.labels" . | nindent 4 }}
    app.kubernetes.io/component: postgres
spec:
  serviceName: {{ include "memoryweave.fullname" . }}-postgres
  replicas: 1
  selector:
    matchLabels:
      {{- include "memoryweave.selectorLabels" . | nindent 6 }}
      app.kubernetes.io/component: postgres
  template:
    metadata:
      labels:
        {{- include "memoryweave.selectorLabels" . | nindent 8 }}
        app.kubernetes.io/component: postgres
    spec:
      containers:
        - name: postgres
          image: {{ .Values.postgres.image }}
          imagePullPolicy: IfNotPresent
          ports:
            - name: postgres
              containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: {{ .Values.postgres.database | quote }}
            - name: POSTGRES_USER
              value: {{ .Values.postgres.user | quote }}
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: {{ include "memoryweave.fullname" . }}-postgres
                  key: postgres-password
            - name: PGDATA
              value: /var/lib/postgresql/data/pgdata
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql/data
            - name: init-scripts
              mountPath: /docker-entrypoint-initdb.d
          livenessProbe:
            exec:
              command: ["pg_isready", "-U", {{ .Values.postgres.user | quote }}]
            initialDelaySeconds: 30
            periodSeconds: 10
          readinessProbe:
            exec:
              command: ["pg_isready", "-U", {{ .Values.postgres.user | quote }},
                        "-d", {{ .Values.postgres.database | quote }}]
            initialDelaySeconds: 5
            periodSeconds: 5
          resources:
            {{- toYaml .Values.postgres.resources | nindent 12 }}
      volumes:
        - name: init-scripts
          configMap:
            name: {{ include "memoryweave.fullname" . }}-postgres-init
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: ["ReadWriteOnce"]
        {{- if .Values.postgres.storage.storageClass }}
        storageClassName: {{ .Values.postgres.storage.storageClass | quote }}
        {{- end }}
        resources:
          requests:
            storage: {{ .Values.postgres.storage.size }}
---
apiVersion: v1
kind: Service
metadata:
  name: {{ include "memoryweave.fullname" . }}-postgres
  labels:
    {{- include "memoryweave.labels" . | nindent 4 }}
spec:
  type: ClusterIP
  ports:
    - port: 5432
      targetPort: postgres
  selector:
    {{- include "memoryweave.selectorLabels" . | nindent 4 }}
    app.kubernetes.io/component: postgres
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ include "memoryweave.fullname" . }}-postgres-init
data:
  01-extensions.sql: |
    CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
    CREATE EXTENSION IF NOT EXISTS "pg_trgm";
---
apiVersion: v1
kind: Secret
metadata:
  name: {{ include "memoryweave.fullname" . }}-postgres
stringData:
  postgres-password: {{ randAlphaNum 32 | quote }}
  # The app DSN is constructed from these components — see configmap.yaml
{{- end }}
```

### 22.4 templates/deployment.yaml

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {{ include "memoryweave.fullname" . }}
  labels:
    {{- include "memoryweave.labels" . | nindent 4 }}
spec:
  {{- if not .Values.autoscaling.enabled }}
  replicas: {{ .Values.replicaCount }}
  {{- end }}
  selector:
    matchLabels:
      {{- include "memoryweave.selectorLabels" . | nindent 6 }}
  template:
    metadata:
      annotations:
        checksum/config: {{ include (print $.Template.BasePath "/configmap.yaml") . | sha256sum }}
        checksum/secret: {{ include (print $.Template.BasePath "/secret.yaml") . | sha256sum }}
        {{- with .Values.podAnnotations }}
        {{- toYaml . | nindent 8 }}
        {{- end }}
      labels:
        {{- include "memoryweave.selectorLabels" . | nindent 8 }}
    spec:
      securityContext:
        {{- toYaml .Values.podSecurityContext | nindent 8 }}
      initContainers:
        # Wait for Postgres to be ready before starting the app
        - name: wait-for-postgres
          image: postgres:16
          command:
            - sh
            - -c
            - |
              until pg_isready -h {{ include "memoryweave.fullname" . }}-postgres \
                               -U {{ .Values.postgres.user }}; do
                echo "Waiting for postgres..."; sleep 2;
              done
      containers:
        - name: memoryweave
          securityContext:
            {{- toYaml .Values.securityContext | nindent 12 }}
          image: "{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}"
          imagePullPolicy: {{ .Values.image.pullPolicy }}
          ports:
            - name: http
              containerPort: 8000
          livenessProbe:
            httpGet:
              path: /health
              port: http
            initialDelaySeconds: 15
            periodSeconds: 30
            failureThreshold: 3
          readinessProbe:
            httpGet:
              path: /ready
              port: http
            initialDelaySeconds: 20
            periodSeconds: 10
            failureThreshold: 3
          envFrom:
            - configMapRef:
                name: {{ include "memoryweave.fullname" . }}
            - secretRef:
                name: {{ include "memoryweave.fullname" . }}
          volumeMounts:
            - name: tmp
              mountPath: /tmp
            {{- if .Values.modelCache.enabled }}
            - name: model-cache
              mountPath: /root/.cache/huggingface
            {{- end }}
          resources:
            {{- toYaml .Values.resources | nindent 12 }}
      volumes:
        - name: tmp
          emptyDir: {}
        {{- if .Values.modelCache.enabled }}
        - name: model-cache
          persistentVolumeClaim:
            claimName: {{ include "memoryweave.fullname" . }}-model-cache
        {{- end }}
```

### 22.5 templates/configmap.yaml

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: {{ include "memoryweave.fullname" . }}
data:
  MEMORYWEAVE_LOGGING__LEVEL: {{ .Values.config.logLevel | quote }}
  MEMORYWEAVE_LOGGING__TRACE_LLM_CALLS: {{ .Values.config.traceLlmCalls | quote }}
  MEMORYWEAVE_INGESTION__ASYNC_WORKERS: {{ .Values.config.ingestionWorkers | quote }}
  MEMORYWEAVE_INGESTION__ENTROPY_THRESHOLD: {{ .Values.config.entropyThreshold | quote }}
  MEMORYWEAVE_INGESTION__QUEUE_POLL_INTERVAL_MS: {{ .Values.config.queuePollIntervalMs | quote }}
  MEMORYWEAVE_INGESTION__CONTRADICTION_STRATEGY: {{ .Values.config.contradictionStrategy | quote }}
  MEMORYWEAVE_RETRIEVAL__RERANK_BY_DEFAULT: {{ .Values.config.rerankerEnabled | quote }}
  MEMORYWEAVE_RETRIEVAL__TEMPORAL_DECAY_FACTOR: {{ .Values.config.temporalDecayFactor | quote }}
  MEMORYWEAVE_RERANKER__MODEL: {{ .Values.config.rerankerModel | quote }}
  MEMORYWEAVE_RERANKER__DEVICE: {{ .Values.config.rerankerDevice | quote }}
  MEMORYWEAVE_TAGS__CACHE_TTL_SECONDS: {{ .Values.config.tagCacheTtlSeconds | quote }}
  MEMORYWEAVE_TAGS__CONSOLIDATION_CRON: {{ .Values.config.consolidationCron | quote }}
  MEMORYWEAVE_TAGS__SPLIT_THRESHOLD: {{ .Values.config.tagSplitThreshold | quote }}
  MEMORYWEAVE_LLM__PROVIDER: {{ .Values.config.llm.provider | quote }}
  MEMORYWEAVE_LLM__N8N__WEBHOOK_URL: {{ .Values.config.llm.n8n.webhookUrl | quote }}
  MEMORYWEAVE_LLM__N8N__REPLY_BASE_URL: {{ .Values.config.llm.n8n.replyBaseUrl | quote }}
  MEMORYWEAVE_LLM__N8N__TIMEOUT_SECONDS: {{ .Values.config.llm.n8n.timeoutSeconds | quote }}
  MEMORYWEAVE_LLM__DIRECT__BASE_URL: {{ .Values.config.llm.direct.baseUrl | quote }}
  MEMORYWEAVE_LLM__DIRECT__MODEL: {{ .Values.config.llm.direct.model | quote }}
  MEMORYWEAVE_EMBEDDING__PROVIDER: {{ .Values.config.embedding.provider | quote }}
  MEMORYWEAVE_EMBEDDING__BASE_URL: {{ .Values.config.embedding.baseUrl | quote }}
  MEMORYWEAVE_EMBEDDING__MODEL: {{ .Values.config.embedding.model | quote }}
  MEMORYWEAVE_EMBEDDING__DIMENSION: {{ .Values.config.embedding.dimension | quote }}
  MEMORYWEAVE_EMBEDDING__BATCH_SIZE: {{ .Values.config.embedding.batchSize | quote }}
  MEMORYWEAVE_STORAGE__QDRANT__URL: "http://{{ include "memoryweave.fullname" . }}-qdrant:6333"
  {{- if .Values.postgres.enabled }}
  MEMORYWEAVE_STORAGE__POSTGRES__DSN: "postgresql://{{ .Values.postgres.user }}:$(POSTGRES_PASSWORD)@{{ include "memoryweave.fullname" . }}-postgres:5432/{{ .Values.postgres.database }}"
  {{- end }}
```

### 22.6 templates/secret.yaml

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: {{ include "memoryweave.fullname" . }}
type: Opaque
stringData:
  MEMORYWEAVE_STORAGE__QDRANT__API_KEY: {{ .Values.secrets.qdrantApiKey | quote }}
  MEMORYWEAVE_LLM__N8N__AUTH_TOKEN: {{ .Values.secrets.llmAuthToken | quote }}
  MEMORYWEAVE_AUTH__API_KEYS: {{ .Values.secrets.apiKeys | quote }}
  {{- if not .Values.postgres.enabled }}
  MEMORYWEAVE_STORAGE__POSTGRES__DSN: {{ .Values.secrets.postgresDsn | quote }}
  {{- end }}
```

### 22.7 templates/cronjob.yaml

```yaml
{{- if .Values.consolidationJob.enabled }}
apiVersion: batch/v1
kind: CronJob
metadata:
  name: {{ include "memoryweave.fullname" . }}-consolidation
spec:
  schedule: {{ .Values.config.consolidationCron | quote }}
  concurrencyPolicy: Forbid
  successfulJobsHistoryLimit: {{ .Values.consolidationJob.successfulJobsHistoryLimit }}
  failedJobsHistoryLimit: {{ .Values.consolidationJob.failedJobsHistoryLimit }}
  jobTemplate:
    spec:
      activeDeadlineSeconds: {{ .Values.consolidationJob.activeDeadlineSeconds }}
      template:
        spec:
          restartPolicy: OnFailure
          containers:
            - name: consolidation
              image: "{{ .Values.image.repository }}:{{ .Values.image.tag | default .Chart.AppVersion }}"
              command: ["python", "-m", "memoryweave.jobs.consolidation"]
              envFrom:
                - configMapRef:
                    name: {{ include "memoryweave.fullname" . }}
                - secretRef:
                    name: {{ include "memoryweave.fullname" . }}
              resources:
                requests:
                  cpu: 500m
                  memory: 512Mi
                limits:
                  cpu: 2000m
                  memory: 1Gi
{{- end }}
```

### 22.8 templates/hpa.yaml + service.yaml + pvc.yaml + _helpers.tpl

These follow standard patterns. The `_helpers.tpl`:

```
{{- define "memoryweave.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "memoryweave.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name (include "memoryweave.name" .) | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}

{{- define "memoryweave.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{ include "memoryweave.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "memoryweave.selectorLabels" -}}
app.kubernetes.io/name: {{ include "memoryweave.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
```

---

## 23. BM25 Sparse Vector Generation

```python
class BM25SparseEncoder:
    """
    Generates sparse BM25 vectors compatible with Qdrant's sparse vector format.
    IDF values are loaded from the bm25_idf Postgres table at startup,
    refreshed by the nightly consolidation job.
    """

    K1 = 1.5
    B  = 0.75

    def __init__(self, avg_doc_length: float = 50.0,
                 idf_table: dict[int, float] = None):
        self.avg_doc_length = avg_doc_length
        self._idf_table = idf_table or {}

    def encode(self, text: str) -> SparseVector:
        tokens = self._tokenize(text)
        tf = Counter(tokens)
        doc_len = len(tokens)

        indices, values = [], []
        for token, freq in tf.items():
            token_id = mmh3.hash(token, signed=False) % (2**24)
            idf = self._idf_table.get(token_id, math.log(10_000))
            tf_norm = (freq * (self.K1 + 1)) / (
                freq + self.K1 * (1 - self.B + self.B * doc_len / self.avg_doc_length)
            )
            score = idf * tf_norm
            if score > 0.01:
                indices.append(token_id)
                values.append(score)

        return SparseVector(indices=indices, values=values)

    def _tokenize(self, text: str) -> list[str]:
        tokens = re.findall(r'\b[a-z]{2,}\b', text.lower())
        return [t for t in tokens if t not in STOPWORDS]

    def update_idf_table(self, idf_table: dict[int, float]) -> None:
        """Called by consolidation job after recomputing IDF from corpus."""
        self._idf_table = idf_table
```

The consolidation job recomputes IDF by scanning all `keywords` in `memory_records`, computing per-token document frequency, and upserting to the `bm25_idf` table. The updated table is pushed to all workers via the `PostgresStore` on the next startup or via a periodic refresh.

---

## 24. UI Design

The UI is a React SPA served as static files by FastAPI at `/ui`. It provides memory browsing, editing, tag tree visualization and editing, temporal history, and consolidation management. The build output is baked into the Docker image.

### 24.1 Tech Stack

| Library | Role |
|---|---|
| React 18 + TypeScript | UI framework |
| Vite | Build tool (output: static files) |
| Tailwind CSS | Styling (utility-first, no component library dependency) |
| Zustand | Global state (memories, tags, user selection) |
| TanStack Query | Server state, caching, pagination |
| TanStack Table | Paginated, filterable memory list |
| Radix UI (headless) | Accessible dialogs, dropdowns, tooltips |
| `@xyflow/react` (React Flow) | Tag tree visualization |
| date-fns | Date formatting |

No component library (no shadcn, no MUI). Tailwind + Radix UI headless primitives give full visual control without fighting a component library's opinions.

### 24.2 Page Layout

```
┌─────────────────────────────────────────────────────────────┐
│  TopBar: MemoryWeave  [User selector ▾]  [Search]  [⚙]    │
├──────────────┬──────────────────────────────────────────────┤
│              │                                              │
│  Sidebar     │  Main Content Area                           │
│              │                                              │
│  Memories    │  (page-specific content)                     │
│  Tags        │                                              │
│  Admin       │                                              │
│              │                                              │
└──────────────┴──────────────────────────────────────────────┘
```

Three pages, navigated via the sidebar. The URL structure under the SPA:

```
/ui/                    → redirect to /ui/memories
/ui/memories            → MemoriesPage
/ui/memories/{id}       → MemoryDetailPanel (right-side drawer)
/ui/tags                → TagsPage
/ui/admin               → AdminPage
```

### 24.3 MemoriesPage

The primary page. Full-width layout with a filter panel on the left and a card list on the right.

```
┌─────────────────────────────────────────────────────────────┐
│  Memories                              [+ Add]  [Export]   │
├──────────────────┬──────────────────────────────────────────┤
│  Filters         │  john@  Sorted by: Recent ▾  [⊞] [☰]   │
│                  ├──────────────────────────────────────────┤
│  Search          │  ┌──────────────────────────────────┐   │
│  [__________]    │  │ John moved from NY to Boston     │   │
│                  │  │ semantic · person.identity       │   │
│  Status          │  │ valid: Mar 1 – present           │   │
│  ○ Valid only    │  │ importance: ████░ 0.8            │   │
│  ○ All           │  └──────────────────────────────────┘   │
│  ○ Invalid only  │  ┌──────────────────────────────────┐   │
│                  │  │ John enjoys hiking on weekends   │   │
│  Memory type     │  │ semantic · person.preferences    │   │
│  ☑ semantic      │  │ valid: Feb 15 – present          │   │
│  ☑ episodic      │  │ importance: ███░░ 0.6            │   │
│  ☑ reflection    │  └──────────────────────────────────┘   │
│                  │  ...                                     │
│  Tags            │                                          │
│  ▶ person        │  ← click any card → opens detail panel  │
│    ▶ preferences │                                          │
│    ▶ identity    │                                          │
│  ▶ context       │                                          │
│  ▶ project       │                                          │
│                  │                                          │
└──────────────────┴──────────────────────────────────────────┘
```

**MemoryCard** shows: content (truncated to 2 lines), memory type badge, tags as pills, validity date range, importance bar. Clicking opens the detail panel as a right-side drawer without navigating away.

**MemoryDetailPanel** (drawer):

```
┌────────────────────────────────────────┐
│  ✕  Memory Detail                      │
├────────────────────────────────────────┤
│  Content                          [Edit]│
│  ┌─────────────────────────────────┐  │
│  │ John moved from New York to     │  │
│  │ Boston last month               │  │
│  └─────────────────────────────────┘  │
│                                        │
│  Type: semantic    Importance: 0.8     │
│                                        │
│  Tags                             [Edit]│
│  [person.identity] [context.location]  │
│                                        │
│  Validity                              │
│  From: 2026-03-01  To: (present)       │
│                                        │
│  Temporal History         [Show all]   │
│  ● 2026-03-01  Created (this record)  │
│  ○ 2025-12-01  Superseded: lives in NY│
│                                        │
│  Source                                │
│  Session: abc123  Turn: 42             │
│  "I moved from New York..."            │
│                                        │
│  [Invalidate]              [Save]      │
└────────────────────────────────────────┘
```

**Editing content:** inline textarea, saves on blur or explicit Save button. Sends `PATCH /api/v1/memories/{id}` with updated content. MemoryWeave re-embeds and re-syncs to Qdrant asynchronously (returns 200 with `reindex_queued: true`).

**Editing tags:** tag pill list with `×` to remove, typeahead to add existing tags. On save: `PATCH /api/v1/memories/{id}` with updated tag array.

**Temporal History** section shows the full chain of superseded records. Each row shows the record's validity window and a summary of what it said. Clicking a historical record opens it read-only.

### 24.4 TagsPage

Two-panel layout: tree on the left, tag detail and memory list on the right.

```
┌────────────────────────┬────────────────────────────────────┐
│  Tag Tree              │  person.preferences.food           │
│                   [+]  │                                    │
│  ▼ person (412)        │  Description                  [Edit]│
│    ▼ identity (88)     │  Memories tagged with food-related  │
│    ▼ preferences (201) │  preferences, restaurants, cooking │
│      ▼ food (87)  ●    │                                    │
│        dining (45)     │  87 memories  · depth 3           │
│        home-cook (42)  │                                    │
│    ▼ relationships (65)│  Memories                [Search] │
│    ▼ health (58)       │  ┌──────────────────────────────┐ │
│  ▼ context (156)       │  │ John enjoys sushi and ramen  │ │
│    ▼ location (89)     │  │ 2026-02-10 · importance 0.7  │ │
│  ▼ project (44)        │  └──────────────────────────────┘ │
│  ▼ knowledge (31)      │  ┌──────────────────────────────┐ │
│  ▼ event (67)          │  │ Prefers Italian cuisine...   │ │
│                        │  └──────────────────────────────┘ │
│  deprecated tags       │                                    │
│  [show 3 deprecated]   │  [Rename]  [Merge into...]        │
└────────────────────────┴────────────────────────────────────┘
```

**Tag tree interactions:**
- Click a node → select it, show detail on right
- Click `▶/▼` → expand/collapse children
- `[+]` button → create new child tag under selected node (opens modal with path preview and description field)
- `[Rename]` → inline rename with path preview showing how child paths will change
- `[Merge into...]` → opens a tag selector; marks this tag deprecated and reassigns all its memories to the target; only available for leaf nodes without children

**Deprecated tags** are hidden by default with a "show N deprecated" toggle. They render with strikethrough and show what they were merged into.

**Create tag modal:**

```
┌─────────────────────────────────────────┐
│  Create new tag under: person.preferences│
│                                          │
│  Label (lowercase-hyphenated):           │
│  [work-style_______________]             │
│                                          │
│  Full path preview:                      │
│  person.preferences.work-style           │
│                                          │
│  Description:                            │
│  [________________________________]      │
│  [________________________________]      │
│                                          │
│  [Cancel]                    [Create]    │
└─────────────────────────────────────────┘
```

### 24.5 AdminPage

```
┌─────────────────────────────────────────────────────────────┐
│  Admin                                                      │
├─────────────────────────────────────────┬───────────────────┤
│  Consolidation                          │  Stats            │
│                                         │                   │
│  Last run: 2026-03-10 03:00 AM (Done)  │  User: john       │
│  Tags merged: 2                         │  Total: 412       │
│  Tags split: 0                          │  Valid: 389       │
│  Reflections created: 3                 │  Invalid: 23      │
│  Duration: 4m 12s                       │  Episodic: 201    │
│                                         │  Semantic: 178    │
│  Next run: 2026-03-11 03:00 AM         │  Reflection: 33   │
│                                         │                   │
│  [Run Now]                              │  Qdrant unsynced: 0│
│                                         │  Queue depth: 0   │
│  Running... ████████░░ 80%  (live poll) │                   │
│                                         │  [Delete All Data]│
└─────────────────────────────────────────┴───────────────────┘
```

**Run Now** button calls `POST /api/v1/admin/consolidate` then polls `GET /api/v1/admin/consolidate/status` every 3 seconds and shows a live progress bar. The progress is estimated from `tags_merged + tags_split + reflections_created` counts returned in the status response.

**Delete All Data** is guarded by a confirmation dialog requiring the user to type the user_id before the button activates.

### 24.6 API Client

All API calls go through a typed client in `ui/src/api/client.ts`:

```typescript
// ui/src/api/client.ts

const BASE = import.meta.env.VITE_API_BASE ?? '';
const API  = `${BASE}/api/v1`;

async function apiFetch<T>(
  path: string,
  options: RequestInit = {}
): Promise<T> {
  const apiKey = localStorage.getItem('memoryweave_api_key');
  const res = await fetch(`${API}${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...(apiKey ? { 'X-API-Key': apiKey } : {}),
      ...options.headers,
    },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new ApiError(res.status, err.detail);
  }
  return res.json();
}

// Typed wrappers — each in their own module (memories.ts, tags.ts, admin.ts)
export const api = {
  memories: {
    list: (params: MemoryListParams) =>
      apiFetch<PagedResponse<MemoryRecord>>(`/memories?${qs(params)}`),
    get: (id: string) =>
      apiFetch<MemoryRecord>(`/memories/${id}`),
    update: (id: string, patch: MemoryPatch) =>
      apiFetch<MemoryRecord>(`/memories/${id}`, {
        method: 'PATCH', body: JSON.stringify(patch) }),
    invalidate: (id: string) =>
      apiFetch<void>(`/memories/${id}`, { method: 'DELETE' }),
    history: (id: string) =>
      apiFetch<MemoryRecord[]>(`/memories/${id}/history`),
    retrieve: (params: RetrieveParams) =>
      apiFetch<RetrieveResponse>(`/retrieve`, {
        method: 'POST', body: JSON.stringify(params) }),
  },
  tags: {
    tree: () => apiFetch<TagTree>('/tags'),
    get: (path: string) =>
      apiFetch<TagNodeDetail>(`/tags/${encodeURIComponent(path)}`),
    create: (node: CreateTagRequest) =>
      apiFetch<TagNode>('/tags', { method: 'POST', body: JSON.stringify(node) }),
    update: (path: string, patch: TagPatch) =>
      apiFetch<TagNode>(`/tags/${encodeURIComponent(path)}`, {
        method: 'PATCH', body: JSON.stringify(patch) }),
    search: (q: string) =>
      apiFetch<TagNode[]>(`/tags/search?q=${encodeURIComponent(q)}`),
  },
  admin: {
    consolidate: () =>
      apiFetch<ConsolidationJob>('/admin/consolidate', { method: 'POST' }),
    consolidateStatus: () =>
      apiFetch<ConsolidationStatus>('/admin/consolidate/status'),
    stats: (userId: string) =>
      apiFetch<UserStats>(`/admin/stats/${userId}`),
    deleteUser: (userId: string) =>
      apiFetch<DeletionResult>(`/admin/user/${userId}`, { method: 'DELETE' }),
  },
};
```

### 24.7 Additional API Endpoints Required by the UI

The following endpoints are needed by the UI that were not in the original API reference:

```
# Memory list with filtering (paginated)
GET /api/v1/memories
    ?user_id=john
    &status=valid          # valid | invalid | all
    &memory_types=semantic,reflection
    &tags=person.preferences
    &q=sushi               # Full-text search on content
    &sort=recent           # recent | importance | created
    &page=1
    &page_size=20

→ 200 {
    "items": [...],
    "total": 412,
    "page": 1,
    "page_size": 20,
    "pages": 21
  }

# Temporal history for a memory (full chain including superseded records)
GET /api/v1/memories/{id}/history
→ 200 [
    { ...current_record, "role": "current" },
    { ...superseded_record, "role": "superseded" },
    ...
  ]

# Soft-invalidate a memory (set t_valid_end = now, marks it invalid)
DELETE /api/v1/memories/{id}
→ 200 { "invalidated": true, "t_valid_end": "..." }

# Update memory content or tags
PATCH /api/v1/memories/{id}
{
  "content": "...",        # optional
  "tags": [...],           # optional — replaces tag list
  "importance": 0.8        # optional
}
→ 200 { ...updated_record, "reindex_queued": true }

# Tag node detail with memory count and children
GET /api/v1/tags/{path}
→ 200 {
    "node": { ...TagNode },
    "children": [...],
    "memory_count_recursive": 201   # includes all descendants
  }

# Merge tag (deprecate this tag, reassign memories to target)
POST /api/v1/tags/{path}/merge
{ "merge_into": "person.preferences.cooking" }
→ 200 { "deprecated": "person.preferences.home-cook",
         "replaced_by": "person.preferences.cooking",
         "memories_reassigned": 42 }

# Consolidation status (for live polling)
GET /api/v1/admin/consolidate/status
→ 200 {
    "last_run": {
      "status": "done",
      "started_at": "...",
      "completed_at": "...",
      "tags_merged": 2,
      "tags_split": 0,
      "reflections_created": 3,
      "duration_seconds": 252
    },
    "current_run": null,           # or running job info
    "next_run_at": "..."
  }

# User stats (for admin panel)
GET /api/v1/admin/stats/{user_id}
→ 200 {
    "total_memories": 412,
    "valid_memories": 389,
    "invalid_memories": 23,
    "by_type": { "semantic": 178, "episodic": 201, "reflection": 33 },
    "top_tags": [{"path": "person.preferences", "count": 201}, ...],
    "qdrant_unsynced": 0,
    "queue_depth": 0,
    "oldest_memory": "...",
    "newest_memory": "..."
  }
```

### 24.8 UI package.json

```json
{
  "name": "memoryweave-ui",
  "version": "0.1.0",
  "private": true,
  "scripts": {
    "dev": "vite",
    "build": "tsc && vite build",
    "preview": "vite preview",
    "typecheck": "tsc --noEmit"
  },
  "dependencies": {
    "react": "^18.3.0",
    "react-dom": "^18.3.0",
    "react-router-dom": "^6.22.0",
    "@tanstack/react-query": "^5.28.0",
    "@tanstack/react-table": "^8.15.0",
    "@xyflow/react": "^12.0.0",
    "@radix-ui/react-dialog": "^1.1.0",
    "@radix-ui/react-dropdown-menu": "^2.1.0",
    "@radix-ui/react-tooltip": "^1.1.0",
    "@radix-ui/react-select": "^2.1.0",
    "zustand": "^4.5.0",
    "date-fns": "^3.6.0",
    "clsx": "^2.1.0"
  },
  "devDependencies": {
    "@types/react": "^18.3.0",
    "@types/react-dom": "^18.3.0",
    "@vitejs/plugin-react": "^4.2.0",
    "typescript": "^5.4.0",
    "vite": "^5.2.0",
    "tailwindcss": "^3.4.0",
    "autoprefixer": "^10.4.0",
    "postcss": "^8.4.0"
  }
}
```

---

## 25. Testing Strategy

### 25.1 Unit Tests (45 passing, no external services)

```
tests/unit/
  test_entropy.py    (15 tests)  entropy_score() across phatic/factual/high-signal inputs
  test_sparse.py     (10 tests)  BM25SparseEncoder — tokenization, scoring, IDF update
  test_mmr.py        (11 tests)  apply_mmr() + _jaccard_similarity()
  test_tags.py        (9 tests)  format_tag_tree_for_prompt() + TagCache TTL/NOTIFY
```

Run: `PYTHONPATH=src pytest tests/unit/ -v`

### 25.2 Stub LLM Provider

`tests/fixtures/stub_llm.py` provides `StubLLMProvider` — a drop-in replacement for `PipelineLLMProvider` that returns responses from `tests/fixtures/llm_responses.json` matched by content substring. No LLM calls, fully deterministic.

```python
class StubLLMProvider:
    async def complete_json(self, system: str, user: str, ...) -> Any:
        # Matches 'extract', 'tag', 'contradict' operations by system prompt keywords
        # Matches fixtures by looking for key phrases in the user message
        # Falls back to 'default' entry for the operation
```

### 25.3 Integration Tests (9 tests, needs live Postgres + Qdrant)

```
tests/integration/
  test_pipeline.py   (9 tests)  full ingest → retrieve pipeline
    - high/low entropy turn handling
    - full pipeline stores memory in Qdrant
    - dedup prevents double-processing the same turn
    - retrieved memory matches query intent
    - context_block is formatted
    - pinned memory always retrieved
    - invalidated memory excluded from default retrieval
    - include_invalid=True returns invalidated memories
```

Run:
```bash
docker compose up -d postgres qdrant
INTEGRATION_TESTS=1 PYTHONPATH=src pytest tests/integration/ -v
```

Integration tests use `StubLLMProvider` — no LLM needed, but the embedding model must be reachable (Ollama or sentence-transformers local mode).

### 25.4 Test Compose Override

```yaml
# docker-compose.test.yml
services:
  memoryweave:
    environment:
      MEMORYWEAVE_PIPELINE_LLM__MODEL: test    # Uses StubLLMProvider
      MEMORYWEAVE_RERANKER__ENABLED: "false"   # Disable for speed
      MEMORYWEAVE_LOGGING__LEVEL: WARNING
      MEMORYWEAVE_AUTH__MODE: none
```
---

## 26. Open Design Questions

These are decisions explicitly deferred to later stages. Decisions already made during Stage 1 are not listed here.

**Reflection trigger policy.** The Generative Agents cumulative-importance threshold of 150 was calibrated for a simulation environment. For a personal assistant with low daily conversation volume, this threshold may never be reached within a single consolidation window. A fallback time-based trigger ("generate reflections if none created in 7 days") should be added alongside the importance threshold. Deferred to Stage 4 (consolidation job implementation).

**Consolidation job mid-run restart.** The CronJob uses `concurrencyPolicy: Forbid`. If a consolidation run takes longer than its schedule interval (unlikely but possible on large datasets after many months of memories), the next run is skipped. If this becomes a problem, the job should use cursor-based pagination rather than a full-table scan. Deferred to Stage 4.

**Multi-user tag ontology.** The current design uses a single shared tag ontology across all users. Tags like `person.preferences.food` are generic enough to work for any user. If MemoryWeave is ever deployed for genuinely separate tenants who need independent taxonomies, the `tag_nodes` and `tag_closure` tables would need a `namespace` column. Not needed for the current homelab use case.

**IDF refresh in workers.** The BM25 IDF table is loaded at startup and refreshed when the consolidation job runs. Workers don't currently reload the table between consolidation runs. A Postgres `NOTIFY` on `bm25_idf` could make this event-driven, consistent with tag cache invalidation. Deferred to Stage 4 when the consolidation job is implemented.

**MCP transport for Kubernetes.** The Stage 2 MCP server uses stdio transport (standard for MCP). For deployment in Kubernetes where the service is accessed over the network, an HTTP+SSE transport wrapper may be needed so MCP clients can connect without running the process locally. This is an area where MCP tooling is still evolving. Deferred to Stage 4.

**UI graph edge weighting.** The Stage 3 graph view defaults to tag-based edges (memories sharing a tag are connected, with edge weight driven by tag hierarchy depth — shared leaf tag = stronger edge, shared parent tag = weaker edge). Semantic similarity edges (based on vector proximity in Qdrant) are available as an optional overlay. The exact visual treatment (color, opacity, thickness) for the two edge types is deferred to Stage 3 implementation.