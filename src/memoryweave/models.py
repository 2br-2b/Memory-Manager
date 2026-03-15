"""
Core data models for MemoryWeave.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


# ─────────────────────────────────────────────────────────────
# Memory record
# ─────────────────────────────────────────────────────────────

class MemoryRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: str
    session_id: Optional[str] = None
    episodic_log_id: Optional[UUID] = None

    memory_type: Literal["episodic", "semantic", "reflection"]
    content: str
    summary: Optional[str] = None
    keywords: list[str] = Field(default_factory=list)

    tags: list[str] = Field(default_factory=list)
    tag_confidence: dict[str, float] = Field(default_factory=dict)

    # Bi-temporal
    t_valid_start: datetime
    t_valid_end: Optional[datetime] = None
    t_system_created: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    t_system_invalidated: Optional[datetime] = None
    is_valid: bool = True

    # Scoring
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    pinned: bool = False          # Pinned memories bypass decay and are always retrieved
    access_count: int = 0
    last_accessed: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    # Provenance
    source_text: Optional[str] = None
    source_memory_ids: list[UUID] = Field(default_factory=lambda: [])
    superseded_by: Optional[UUID] = None
    contradicts: list[UUID] = Field(default_factory=lambda: [])
    contradiction_checked: bool = False
    contradiction_strategy: str = "invalidate_old"

    # Qdrant sync state
    qdrant_id: UUID = Field(default_factory=uuid4)
    qdrant_synced: bool = False

    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MemoryRecordWithScore(BaseModel):
    memory: MemoryRecord
    score: float
    score_breakdown: dict[str, float] = Field(default_factory=dict)


# ─────────────────────────────────────────────────────────────
# Episodic log
# ─────────────────────────────────────────────────────────────

class EpisodicEntry(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: str
    session_id: str
    turn_index: int
    role: Literal["user", "assistant", "system"]
    content: str
    timestamp: datetime
    entropy_score: float = 0.0
    importance_flag: bool = False
    processed: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ─────────────────────────────────────────────────────────────
# Tag tree
# ─────────────────────────────────────────────────────────────

class TagNode(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    path: str                          # e.g. "person.preferences.food"
    label: str                         # e.g. "food"
    parent_path: Optional[str] = None
    description: str = ""
    depth: int = 0
    memory_count: int = 0
    is_deprecated: bool = False
    deprecated_replaced_by: Optional[str] = None
    split_from: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class TagTree(BaseModel):
    nodes: dict[str, TagNode]          # path -> TagNode
    roots: list[str]                   # root-level paths


# ─────────────────────────────────────────────────────────────
# Ingestion job
# ─────────────────────────────────────────────────────────────

class IngestionJob(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: str
    session_id: Optional[str] = None
    priority: int = Field(default=2, ge=1, le=3)   # 1=high, 2=normal, 3=low
    status: Literal["queued", "processing", "done", "failed", "partial"] = "queued"
    payload: dict[str, Any] = Field(default_factory=dict)
    turns_submitted: int = 0
    turns_processed: int = 0
    facts_extracted: int = 0
    retry_count: int = 0
    next_retry_at: Optional[datetime] = None
    error_message: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None


# ─────────────────────────────────────────────────────────────
# API request / response schemas
# ─────────────────────────────────────────────────────────────

class IngestTurnRequest(BaseModel):
    user_id: str
    session_id: str
    turn_index: int
    role: Literal["user", "assistant", "system"]
    content: str
    timestamp: Optional[datetime] = None


class IngestTurnResponse(BaseModel):
    job_id: UUID
    status: str
    skipped: bool = False


class RetrieveFilters(BaseModel):
    tags: Optional[list[str]] = None          # Filter to memories with any of these tags (or subtree)
    memory_types: Optional[list[str]] = None
    valid_at: Optional[datetime] = None       # Point-in-time query
    min_importance: Optional[float] = None


class RetrieveRequest(BaseModel):
    user_id: str
    query: str
    top_k: int = 10
    filters: Optional[RetrieveFilters] = None
    include_invalid: bool = False
    rerank: bool = True
    mmr: bool = True


class RetrieveResponse(BaseModel):
    memories: list[MemoryRecordWithScore]
    context_block: str                        # Pre-formatted for injection into a system prompt
    retrieval_meta: dict[str, Any]


class MemoryListRequest(BaseModel):
    user_id: str
    status: Literal["valid", "invalid", "all"] = "valid"
    memory_types: Optional[list[str]] = None
    tags: Optional[list[str]] = None
    q: Optional[str] = None
    sort: Literal["recent", "importance", "created"] = "recent"
    page: int = 1
    page_size: int = 20


class MemoryListResponse(BaseModel):
    items: list[MemoryRecord]
    total: int
    page: int
    page_size: int
    pages: int


class MemoryPatch(BaseModel):
    content: Optional[str] = None
    tags: Optional[list[str]] = None
    importance: Optional[float] = None
    pinned: Optional[bool] = None
    summary: Optional[str] = None


class CreateTagRequest(BaseModel):
    path: str
    description: str = ""


class TagPatch(BaseModel):
    description: Optional[str] = None


class MergeTagRequest(BaseModel):
    merge_into: str


class ConsolidationStatus(BaseModel):
    last_run: Optional[dict[str, Any]] = None
    current_run: Optional[dict[str, Any]] = None
    next_run_at: Optional[datetime] = None


class UserStats(BaseModel):
    total_memories: int
    valid_memories: int
    invalid_memories: int
    pinned_memories: int
    by_type: dict[str, int]
    top_tags: list[dict[str, Any]]
    qdrant_unsynced: int
    queue_depth: int
    oldest_memory: Optional[datetime] = None
    newest_memory: Optional[datetime] = None


# Models are defined in dependency order — no rebuild needed
