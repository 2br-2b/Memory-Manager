"""
MemoryWeave FastAPI application.

Stage 1: Core storage + pipeline + minimal test interface.
The MCP server will be added in Stage 2.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Optional

import structlog
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from memoryweave.auth import AuthMiddleware
from memoryweave.config import get_settings, Settings
from memoryweave.jobs.worker import IngestionWorker, periodic_qdrant_resync
from memoryweave.llm.pipeline import PipelineLLMProvider
from memoryweave.models import (
    ApiKeyCreateRequest,
    ApiKeyCreateResponse,
    ApiKeyRecord,
    IngestTurnRequest,
    IngestTurnResponse,
    MemoryListResponse,
    MemoryPatch,
    MemoryRecord,
    RetrieveRequest,
    RetrieveResponse,
    UserStats,
    CreateTagRequest,
    TagPatch,
    MergeTagRequest,
    QuestionStatus,
    QuestionPriority,
    QuestionPatch,
    ConversationSearchRequest,
)
from memoryweave.processing.embedding import EmbeddingProvider, make_embedding_provider
from memoryweave.processing.reranker import CrossEncoderReranker
from memoryweave.processing.sparse import BM25SparseEncoder
from memoryweave.services.consolidation import ConsolidationService
from memoryweave.services.ingestion import IngestionService
from memoryweave.services.retrieval import RetrievalService
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.qdrant import QdrantStore
from memoryweave.storage.tag_cache import TagCache

logger = structlog.get_logger(__name__)

# ─────────────────────────────────────────────────────────────
# Application state (populated during lifespan startup)
# ─────────────────────────────────────────────────────────────

class AppState:
    settings: Settings
    postgres: PostgresStore
    qdrant: QdrantStore
    embedder: EmbeddingProvider
    sparse_encoder: BM25SparseEncoder
    reranker: CrossEncoderReranker
    tag_cache: TagCache
    llm: PipelineLLMProvider
    ingestion_service: IngestionService
    retrieval_service: RetrievalService
    consolidation_service: ConsolidationService
    workers: list[asyncio.Task[None]]
    background_tasks: list[asyncio.Task[None]]


state = AppState()


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    state.settings = settings

    # ── Configure logging ─────────────────────────────────────
    _configure_logging(settings)
    logger.info("MemoryWeave starting", version="0.1.0-stage1")

    # ── Run database migrations ───────────────────────────────
    from memoryweave.migrations import run_migrations
    logger.info("Running database migrations")
    await run_migrations(settings.storage.postgres.dsn)
    logger.info("Migrations complete")

    # ── Connect storage ───────────────────────────────────────
    state.postgres = PostgresStore(settings.storage.postgres)
    await state.postgres.connect()

    state.embedder = make_embedding_provider(settings.embedding)
    state.sparse_encoder = BM25SparseEncoder()

    state.qdrant = QdrantStore(settings.storage.qdrant, state.embedder.dimension)
    await state.qdrant.connect()

    # ── Load IDF table ─────────────────────────────────────────
    idf_table = await state.postgres.load_idf_table()
    if idf_table:
        state.sparse_encoder.update_idf_table(idf_table)
        logger.info("BM25 IDF table loaded", tokens=len(idf_table))

    # ── Seed tags + ensure Qdrant collections ─────────────────
    await state.postgres.seed_initial_tags()
    for user_id in await state.postgres.get_distinct_user_ids():
        await state.qdrant.ensure_collection(user_id)

    # ── Tag cache ──────────────────────────────────────────────
    state.tag_cache = TagCache(ttl_seconds=settings.tags.cache_ttl_seconds)
    state.tag_cache.set_loader(state.postgres.load_full_tag_tree)

    # ── Load reranker ──────────────────────────────────────────
    state.reranker = CrossEncoderReranker(settings.reranker)
    await state.reranker.load()
    logger.info("Cross-encoder reranker loaded", model=settings.reranker.model)

    # ── Pipeline LLM ──────────────────────────────────────────
    state.llm = PipelineLLMProvider(settings.pipeline_llm, trace=settings.logging.trace_llm_calls)
    healthy = await state.llm.health_check()
    if not healthy:
        logger.warning(
            "Pipeline LLM health check failed — ingestion will degrade",
            model=settings.pipeline_llm.model,
        )

    # ── Services ───────────────────────────────────────────────
    state.ingestion_service = IngestionService(
        settings=settings.ingestion,
        postgres=state.postgres,
        qdrant=state.qdrant,
        llm=state.llm,
        embedder=state.embedder,
        sparse_encoder=state.sparse_encoder,
        tag_cache=state.tag_cache,
    )
    state.retrieval_service = RetrievalService(
        settings=settings.retrieval,
        postgres=state.postgres,
        qdrant=state.qdrant,
        embedder=state.embedder,
        sparse_encoder=state.sparse_encoder,
        reranker=state.reranker,
    )
    state.consolidation_service = ConsolidationService(
        postgres=state.postgres,
        llm=state.llm,
        tag_cache=state.tag_cache,
        settings=settings.consolidation,
    )

    # ── Background tasks ───────────────────────────────────────
    notify_task = asyncio.create_task(
        state.postgres.listen_for_notifications(
            "tag_tree_updated", state.tag_cache.invalidate
        ),
        name="notify-listener",
    )
    resync_task = asyncio.create_task(
        periodic_qdrant_resync(
            state.postgres, state.qdrant, state.embedder, state.sparse_encoder
        ),
        name="qdrant-resync",
    )
    workers = [
        asyncio.create_task(
            IngestionWorker(
                settings.ingestion, state.postgres, state.ingestion_service, i
            ).run(),
            name=f"worker-{i}",
        )
        for i in range(settings.ingestion.async_workers)
    ]
    state.workers = workers
    state.background_tasks = [notify_task, resync_task]

    logger.info(
        "MemoryWeave ready",
        workers=len(workers),
        llm_model=settings.pipeline_llm.model,
        embedding_model=settings.embedding.model,
    )
    async with _mcp_server.session_manager.run():
        yield

    # ── Shutdown ───────────────────────────────────────────────
    logger.info("MemoryWeave shutting down")
    for task in [*workers, *state.background_tasks]:
        task.cancel()
    await asyncio.gather(*workers, *state.background_tasks, return_exceptions=True)
    await state.postgres.close()
    await state.qdrant.close()
    logger.info("Shutdown complete")


# ─────────────────────────────────────────────────────────────
# FastAPI app
# ─────────────────────────────────────────────────────────────

app = FastAPI(
    title="MemoryWeave",
    description="Long-term memory service for LLM agents — Stage 1",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*", "Authorization", "X-Api-Key"],
    allow_credentials=True,
)
app.add_middleware(
    AuthMiddleware,
    get_postgres=lambda: state.postgres if hasattr(state, "postgres") else None,
)

# Build MCP ASGI app (lazy-initialises session_manager) and mount at /mcp.
# The session_manager lifespan is driven inside the FastAPI lifespan below.
from memoryweave.mcp.server import mcp as _mcp_server
_mcp_asgi_app = _mcp_server.streamable_http_app()
app.mount("/mcp", _mcp_asgi_app)


# ─────────────────────────────────────────────────────────────
# Health
# ─────────────────────────────────────────────────────────────

@app.get("/api/v1/auth/mode", tags=["auth"])
async def auth_mode():
    """Return the current auth mode. Always public — used by the dashboard to decide whether to show the login screen."""
    return {"mode": state.settings.auth.mode}


@app.get("/health", tags=["health"])
async def health():
    return {"status": "ok", "version": "0.1.0"}


@app.get("/ready", tags=["health"])
async def ready():
    checks = {}
    ok = True

    try:
        await state.postgres.execute("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as e:
        checks["postgres"] = f"error: {e}"
        ok = False

    try:
        healthy = await state.qdrant.health_check()
        checks["qdrant"] = "ok" if healthy else "error"
        if not healthy:
            ok = False
    except Exception as e:
        checks["qdrant"] = f"error: {e}"
        ok = False

    checks["queue_depth"] = await state.postgres.job_queue_depth()
    checks["llm_model"] = state.settings.pipeline_llm.model

    from fastapi.responses import JSONResponse
    return JSONResponse(
        {"status": "ok" if ok else "degraded", "checks": checks},
        status_code=200 if ok else 503,
    )


# ─────────────────────────────────────────────────────────────
# Ingestion
# ─────────────────────────────────────────────────────────────

@app.post("/api/v1/ingest/turn", response_model=IngestTurnResponse, tags=["ingest"])
async def ingest_turn(request: IngestTurnRequest):
    """Log a conversation turn and queue it for memory extraction."""
    job = await state.ingestion_service.enqueue_turn(request)
    return IngestTurnResponse(
        job_id=job.id,
        status=job.status,
        skipped=job.status == "done" and job.facts_extracted == 0,
    )


@app.get("/api/v1/ingest/job/{job_id}", tags=["ingest"])
async def get_job(job_id: str):
    """Check the status of an ingestion job."""
    from uuid import UUID
    job = await state.postgres.get_job(UUID(job_id))
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


# ─────────────────────────────────────────────────────────────
# Retrieval
# ─────────────────────────────────────────────────────────────

@app.post("/api/v1/retrieve", response_model=RetrieveResponse, tags=["retrieve"])
async def retrieve(request: RetrieveRequest):
    """Hybrid memory retrieval with optional reranking and MMR diversity."""
    return await state.retrieval_service.retrieve(
        user_id=request.user_id,
        query=request.query,
        top_k=request.top_k,
        filters=request.filters,
        include_invalid=request.include_invalid,
        rerank=request.rerank,
        use_mmr=request.mmr,
    )


# ─────────────────────────────────────────────────────────────
# Memories CRUD
# ─────────────────────────────────────────────────────────────

@app.get("/api/v1/memories", response_model=MemoryListResponse, tags=["memories"])
async def list_memories(
    user_id: str = Query(...),
    status: str = Query("valid"),
    memory_types: Optional[str] = Query(None, description="Comma-separated"),
    tags: Optional[str] = Query(None, description="Comma-separated"),
    q: Optional[str] = Query(None),
    sort: str = Query("recent"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    types_list = memory_types.split(",") if memory_types else None
    tags_list = tags.split(",") if tags else None

    items, total = await state.postgres.list_memories(
        user_id=user_id,
        status=status,
        memory_types=types_list,
        tags=tags_list,
        q=q,
        sort=sort,
        page=page,
        page_size=page_size,
    )
    import math
    return MemoryListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        pages=math.ceil(total / page_size) if total else 1,
    )


@app.get("/api/v1/memories/{memory_id}", response_model=MemoryRecord, tags=["memories"])
async def get_memory(memory_id: str):
    from uuid import UUID
    memory = await state.postgres.get_memory(UUID(memory_id))
    if not memory:
        raise HTTPException(status_code=404, detail="Memory not found")
    return memory


@app.get("/api/v1/memories/{memory_id}/history", tags=["memories"])
async def get_memory_history(memory_id: str):
    from uuid import UUID
    return await state.postgres.get_memory_history(UUID(memory_id))


@app.patch("/api/v1/memories/{memory_id}", response_model=MemoryRecord, tags=["memories"])
async def patch_memory(memory_id: str, patch: MemoryPatch):
    from uuid import UUID
    updated = await state.postgres.patch_memory(UUID(memory_id), patch)
    if not updated:
        raise HTTPException(status_code=404, detail="Memory not found")
    # If content changed, re-embed async (fire and forget)
    if patch.content is not None:
        asyncio.create_task(_reembed_memory(updated))
    return updated


@app.delete("/api/v1/memories/{memory_id}", tags=["memories"])
async def invalidate_memory(memory_id: str):
    from uuid import UUID
    success = await state.postgres.invalidate_memory(UUID(memory_id))
    if not success:
        raise HTTPException(status_code=404, detail="Memory not found or already invalid")
    return {"invalidated": True}


@app.post("/api/v1/memories/{memory_id}/pin", response_model=MemoryRecord, tags=["memories"])
async def pin_memory(memory_id: str):
    """Pin a memory so it bypasses decay and is always retrieved."""
    from uuid import UUID
    patch = MemoryPatch(pinned=True)
    updated = await state.postgres.patch_memory(UUID(memory_id), patch)
    if not updated:
        raise HTTPException(status_code=404, detail="Memory not found")
    return updated


@app.post("/api/v1/memories/{memory_id}/unpin", response_model=MemoryRecord, tags=["memories"])
async def unpin_memory(memory_id: str):
    """Unpin a memory."""
    from uuid import UUID
    patch = MemoryPatch(pinned=False)
    updated = await state.postgres.patch_memory(UUID(memory_id), patch)
    if not updated:
        raise HTTPException(status_code=404, detail="Memory not found")
    return updated


async def _reembed_memory(memory: MemoryRecord) -> None:
    try:
        dense = await state.embedder.embed_one(memory.content)
        sparse = state.sparse_encoder.encode(memory.content)
        await state.qdrant.upsert_memory(memory, dense, sparse)
        await state.postgres.mark_qdrant_synced(memory.id)
    except Exception as e:
        logger.warning("Re-embed failed", memory_id=str(memory.id), error=str(e))


# ─────────────────────────────────────────────────────────────
# Tags
# ─────────────────────────────────────────────────────────────

@app.get("/api/v1/tags", tags=["tags"])
async def list_tags(include_deprecated: bool = Query(False)) -> dict[str, object]:
    tree = await state.tag_cache.get_tree()
    if not tree:
        return {"nodes": {}, "roots": []}
    nodes = {
        path: node.model_dump()
        for path, node in tree.nodes.items()
        if include_deprecated or not node.is_deprecated
    }
    return {"nodes": nodes, "roots": tree.roots}


@app.get("/api/v1/tags/{path:path}", tags=["tags"])
async def get_tag(path: str):
    node = await state.postgres.get_tag_node(path)
    if not node:
        raise HTTPException(status_code=404, detail="Tag not found")

    # Get children
    tree = await state.tag_cache.get_tree()
    children = []
    if tree:
        children = [
            p for p, n in tree.nodes.items()
            if n.parent_path == path
        ]

    return {"node": node, "children": children}


@app.post("/api/v1/tags", tags=["tags"])
async def create_tag(request: CreateTagRequest):
    parts = request.path.split(".")
    if len(parts) > 5:
        raise HTTPException(status_code=400, detail="Tag depth exceeds maximum (5)")
    parent = ".".join(parts[:-1]) if len(parts) > 1 else None
    if parent:
        existing = await state.postgres.get_tag_node(parent)
        if not existing:
            raise HTTPException(status_code=400, detail=f"Parent tag '{parent}' does not exist")
    node = await state.postgres.create_tag(request.path, request.description, parent)
    state.tag_cache.invalidate()
    return node


@app.patch("/api/v1/tags/{path:path}", tags=["tags"])
async def update_tag(path: str, patch: TagPatch):
    node = await state.postgres.update_tag(path, patch.description)
    if not node:
        raise HTTPException(status_code=404, detail="Tag not found")
    state.tag_cache.invalidate()
    return node


@app.post("/api/v1/tags/{path:path}/merge", tags=["tags"])
async def merge_tag(path: str, request: MergeTagRequest):
    source = await state.postgres.get_tag_node(path)
    if not source:
        raise HTTPException(status_code=404, detail="Source tag not found")
    target = await state.postgres.get_tag_node(request.merge_into)
    if not target:
        raise HTTPException(status_code=404, detail=f"Target tag '{request.merge_into}' not found")
    count = await state.postgres.merge_tag(path, request.merge_into)
    state.tag_cache.invalidate()
    return {
        "deprecated": path,
        "replaced_by": request.merge_into,
        "memories_reassigned": count,
    }

# ─────────────────────────────────────────────────────────────
# Questions
# ─────────────────────────────────────────────────────────────

@app.get("/api/v1/questions/", tags=["questions"])
async def get_questions(user_id: str, status: Optional[QuestionStatus] = None, priority: Optional[QuestionPriority] = None):
    questions = await state.postgres.get_questions(user_id, status, priority)
    return {"questions": questions}


@app.patch("/api/v1/questions/{question_id}", tags=["questions"])
async def patch_question(question_id: str, patch: QuestionPatch):
    """Update a clarification question's status (answer, dismiss, etc.)."""
    from uuid import UUID
    updated = await state.postgres.update_question_status(
        UUID(question_id), patch.status, patch.answer
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Question not found")
    return updated


# ─────────────────────────────────────────────────────────────
# Conversations
# ─────────────────────────────────────────────────────────────

@app.get("/api/v1/conversations", tags=["conversations"])
async def list_conversations(
    user_id: str = Query(...),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
):
    """List conversation sessions for a user, ordered by most recent."""
    import math
    sessions, total = await state.postgres.list_sessions(user_id, page, page_size)
    return {
        "sessions": sessions,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": math.ceil(total / page_size) if total else 1,
    }


@app.post("/api/v1/conversations/search", tags=["conversations"])
async def search_conversations(request: ConversationSearchRequest):
    """Full-text search over raw conversation history."""
    turns = await state.postgres.search_conversations(
        user_id=request.user_id,
        query=request.query,
        session_id=request.session_id,
        date_from=request.date_from,
        date_to=request.date_to,
        top_k=request.top_k,
    )
    return {"query": request.query, "turns": turns}


# ─────────────────────────────────────────────────────────────
# Admin
# ─────────────────────────────────────────────────────────────

@app.get("/api/v1/admin/stats/{user_id}", response_model=UserStats, tags=["admin"])
async def user_stats(user_id: str):
    return await state.postgres.get_user_stats(user_id)


@app.delete("/api/v1/admin/user/{user_id}", tags=["admin"])
async def delete_user(user_id: str):
    await state.qdrant.delete_collection(user_id)
    result = await state.postgres.delete_user_data(user_id)
    return {"deleted": True, **result}


# ─────────────────────────────────────────────────────────────
# API key management
# ─────────────────────────────────────────────────────────────

@app.post("/api/v1/admin/api-keys", response_model=ApiKeyCreateResponse, tags=["admin"])
async def create_api_key(request: ApiKeyCreateRequest):
    """Generate a new API key bound to a user_id. The plaintext key is returned once."""
    from memoryweave.auth import generate_api_key
    plaintext, key_hash = generate_api_key()
    key_prefix = plaintext[:10]
    record = await state.postgres.create_api_key(
        name=request.name,
        user_id=request.user_id,
        key_hash=key_hash,
        key_prefix=key_prefix,
    )
    return ApiKeyCreateResponse(key=plaintext, record=record)


@app.get("/api/v1/admin/api-keys", response_model=list[ApiKeyRecord], tags=["admin"])
async def list_api_keys(user_id: Optional[str] = Query(None)):
    """List all API keys (optionally filtered by user_id)."""
    return await state.postgres.list_api_keys(user_id=user_id)


@app.delete("/api/v1/admin/api-keys/{key_id}", tags=["admin"])
async def revoke_api_key(key_id: str):
    """Revoke an API key by its ID."""
    from uuid import UUID
    success = await state.postgres.revoke_api_key(UUID(key_id))
    if not success:
        raise HTTPException(status_code=404, detail="Key not found or already revoked")
    return {"revoked": True}


@app.get("/api/v1/admin/consolidate/status", tags=["admin"])
async def consolidation_status():
    last = await state.postgres.get_last_consolidation_run()
    return {"last_run": last, "current_run": None}


@app.post("/api/v1/admin/consolidate", tags=["admin"])
async def trigger_consolidation():
    """Manually trigger the tag consolidation job (merge, split, prune)."""
    try:
        result = await state.consolidation_service.run(triggered_by="api")
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ─────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────

def _configure_logging(settings: Settings) -> None:
    import logging
    level = getattr(logging, settings.logging.level.upper(), logging.INFO)

    if settings.logging.format == "json":
        structlog.configure(
            processors=[
                structlog.stdlib.filter_by_level,
                structlog.stdlib.add_logger_name,
                structlog.stdlib.add_log_level,
                structlog.processors.TimeStamper(fmt="iso"),
                structlog.processors.JSONRenderer(),
            ],
            wrapper_class=structlog.stdlib.BoundLogger,
            context_class=dict,
            logger_factory=structlog.stdlib.LoggerFactory(),
        )
    else:
        structlog.configure(
            processors=[
                structlog.stdlib.filter_by_level,
                structlog.stdlib.add_logger_name,
                structlog.stdlib.add_log_level,
                structlog.processors.TimeStamper(fmt="%H:%M:%S"),
                structlog.dev.ConsoleRenderer(),
            ],
            wrapper_class=structlog.stdlib.BoundLogger,
            context_class=dict,
            logger_factory=structlog.stdlib.LoggerFactory(),
        )
    logging.basicConfig(level=level)
