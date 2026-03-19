"""
Core data models for PersisTag.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional
from uuid import UUID, uuid4

from pydantic import BaseModel, Field


def _empty_uuid_list() -> list[UUID]:
    return []


# ─────────────────────────────────────────────────────────────
# Enums
# ─────────────────────────────────────────────────────────────

class MemoryType(str, Enum):
    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    REFLECTION = "reflection"


class EpistemologicalStatus(str, Enum):
    FACT = "fact"
    OPINION = "opinion"
    BELIEF = "belief"
    PREFERENCE = "preference"
    HYPOTHESIS = "hypothesis"
    INTENTION = "intention"


class MemoryCategory(str, Enum):
    TRAIT = "trait"
    STATE = "state"
    VALUE = "value"           # Worldview beliefs, values (renamed from BELIEF to avoid confusion with EpistemologicalStatus)
    GOAL = "goal"
    ANTI_GOAL = "anti_goal"
    RELATIONSHIP = "relationship"
    EVENT = "event"
    PROCEDURE = "procedure"
    ENVIRONMENT = "environment"
    SKILL = "skill"
    CONSTRAINT = "constraint"
    HABIT = "habit"
    IDENTITY = "identity"
    KNOWLEDGE = "knowledge"
    UNCATEGORIZED = "uncategorized"


class MemoryScope(str, Enum):
    GLOBAL = "global"
    SESSION = "session"


class SourceType(str, Enum):
    CONVERSATION = "conversation"
    NOTE = "note"
    DOCUMENT = "document"
    MCP_TOOL = "mcp_tool"
    WEB = "web"
    SYSTEM = "system"


class ContradictionStrategy(str, Enum):
    INVALIDATE_OLD = "invalidate_old"
    FLAG_CONFLICT = "flag_conflict"
    KEEP_BOTH = "keep_both"


class QuestionPriority(str, Enum):
    CRITICAL = "critical"
    NORMAL = "normal"
    LOW = "low"


class QuestionStatus(str, Enum):
    PENDING = "pending"
    ANSWERED = "answered"
    DISMISSED = "dismissed"
    AUTO_ANSWERED = "auto_answered"


class TurnRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"


class JobStatus(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    DONE = "done"
    FAILED = "failed"
    PARTIAL = "partial"


class MemoryFilterStatus(str, Enum):
    VALID = "valid"
    INVALID = "invalid"
    ALL = "all"


class MemorySortOrder(str, Enum):
    RECENT = "recent"
    IMPORTANCE = "importance"
    CREATED = "created"


class ApiKeyScope(str, Enum):
    USER = "user"
    ADMIN = "admin"


# ─────────────────────────────────────────────────────────────
# User
# ─────────────────────────────────────────────────────────────

class User(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    external_id: str
    total_turns_ingested: int = 0
    total_bytes_ingested: int = 0
    total_memories_stored: int = 0
    # Per-user overrides (None = use global config default)
    max_active_questions: Optional[int] = None
    question_stale_days: Optional[int] = None
    max_question_length: Optional[int] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ─────────────────────────────────────────────────────────────
# Clarification question
# ─────────────────────────────────────────────────────────────

class ClarificationQuestion(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: str
    question: str
    context: Optional[str] = None
    source_memory_ids: list[UUID] = Field(default_factory=_empty_uuid_list)
    priority: QuestionPriority = QuestionPriority.NORMAL
    status: QuestionStatus = QuestionStatus.PENDING
    presented_to_user: bool = False
    presented_at: Optional[datetime] = None
    auto_answerable: bool = False
    mcp_tool_hint: Optional[str] = None
    auto_answer_attempted: bool = False
    auto_answer_attempted_at: Optional[datetime] = None
    answered_at: Optional[datetime] = None
    answer: Optional[str] = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ─────────────────────────────────────────────────────────────
# Memory record
# ─────────────────────────────────────────────────────────────

class MemoryRecord(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: str
    session_id: Optional[str] = None
    episodic_log_id: Optional[UUID] = None

    memory_type: MemoryType
    content: str
    summary: Optional[str] = None
    keywords: list[str] = Field(default_factory=list)

    tags: list[str] = Field(default_factory=list)
    tag_confidence: dict[str, float] = Field(default_factory=dict)

    # Classification
    epistemological_status: EpistemologicalStatus = EpistemologicalStatus.FACT
    memory_category: MemoryCategory = MemoryCategory.UNCATEGORIZED
    scope: MemoryScope = MemoryScope.GLOBAL

    # Source provenance
    source_type: SourceType = SourceType.CONVERSATION
    source_mcp_tool: Optional[str] = None
    source_document_id: Optional[str] = None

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
    source_memory_ids: list[UUID] = Field(default_factory=_empty_uuid_list)
    superseded_by: Optional[UUID] = None
    contradicts: list[UUID] = Field(default_factory=_empty_uuid_list)
    contradiction_checked: bool = False
    contradiction_strategy: ContradictionStrategy = ContradictionStrategy.INVALIDATE_OLD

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
    role: TurnRole
    content: str
    timestamp: datetime
    entropy_score: float = 0.0
    importance_flag: bool = False
    processed: bool = False
    content_hash: Optional[str] = None
    storage_bytes: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


# ─────────────────────────────────────────────────────────────
# Tag tree
# ─────────────────────────────────────────────────────────────

class TagNode(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    path: str                          # e.g. "user.preferences.food"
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


class QuestionsResponse(BaseModel):
    questions: list[ClarificationQuestion]


class AuthModeResponse(BaseModel):
    mode: str


class DeleteMemoriesResponse(BaseModel):
    deleted: bool
    memories: int
    episodes: int


# ─────────────────────────────────────────────────────────────
# Ingestion job
# ─────────────────────────────────────────────────────────────

class IngestionJob(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    user_id: str
    session_id: Optional[str] = None
    priority: int = Field(default=2, ge=1, le=3)   # 1=high, 2=normal, 3=low
    status: JobStatus = JobStatus.QUEUED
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
    user_id: str = ""  # set by the route handler from auth state; not accepted from callers
    session_id: str
    turn_index: Optional[int] = None   # auto-increments if omitted
    role: TurnRole
    content: str
    timestamp: Optional[datetime] = None
    source_type: str = "conversation"
    source_mcp_tool: Optional[str] = None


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
    user_id: str = ""  # set by the route handler from auth state; not accepted from callers
    query: str
    top_k: int = 10
    filters: Optional[RetrieveFilters] = None
    include_invalid: bool = False
    rerank: bool = True
    mmr: bool = True
    session_id: Optional[str] = None
    system_context: Optional[str] = None     # e.g. "claude-code"; boosts context.system.* tags


class RetrieveResponse(BaseModel):
    memories: list[MemoryRecordWithScore]
    context_block: str                        # Pre-formatted for injection into a system prompt
    retrieval_meta: dict[str, Any]


class MemoryListRequest(BaseModel):
    user_id: str
    status: MemoryFilterStatus = MemoryFilterStatus.VALID
    memory_types: Optional[list[str]] = None
    tags: Optional[list[str]] = None
    q: Optional[str] = None
    sort: MemorySortOrder = MemorySortOrder.RECENT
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


class QuestionPatch(BaseModel):
    status: QuestionStatus
    answer: Optional[str] = None


class ConversationSearchRequest(BaseModel):
    user_id: str = ""  # set by the route handler from auth state; not accepted from callers
    query: str
    session_id: Optional[str] = None
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    top_k: int = Field(default=10, ge=1, le=100)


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
    total_turns_ingested: int = 0
    total_bytes_ingested: int = 0


# ─────────────────────────────────────────────────────────────
# API key management
# ─────────────────────────────────────────────────────────────

class ApiKeyRecord(BaseModel):
    id: UUID
    name: str
    user_id: str
    key_prefix: str            # first 10 chars of the plaintext key, for display
    scope: ApiKeyScope = ApiKeyScope.USER
    created_at: datetime
    last_used_at: Optional[datetime] = None
    revoked_at: Optional[datetime] = None

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class ApiKeyCreateRequest(BaseModel):
    name: str
    user_id: str
    scope: ApiKeyScope = ApiKeyScope.USER


class ApiKeyCreateResponse(BaseModel):
    key: str                   # plaintext — shown ONCE, never stored
    record: ApiKeyRecord


# Models are defined in dependency order — no rebuild needed

