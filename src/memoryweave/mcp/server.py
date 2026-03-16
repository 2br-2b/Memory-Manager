"""
MemoryWeave MCP server.

Runs as a subprocess over stdio — the MCP host spawns this process:
    python -m memoryweave.mcp.server

Any MCP-compatible host (Claude Desktop, Claude Code, Cursor, N8n) connects
identically. All 13 tools are exposed. The server reads MEMORYWEAVE_* env vars
and connects directly to Postgres + Qdrant (no FastAPI HTTP layer).
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Optional
from uuid import UUID

import mcp.types as types
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.shared.message import SessionMessage

from memoryweave.config import get_settings
from memoryweave.llm.pipeline import PipelineLLMProvider
from memoryweave.migrations import run_migrations
from memoryweave.models import (
    IngestTurnRequest,
    MemoryPatch,
    RetrieveFilters,
)
from memoryweave.processing.embedding import make_embedding_provider
from memoryweave.processing.reranker import CrossEncoderReranker
from memoryweave.processing.sparse import BM25SparseEncoder
from memoryweave.services.ingestion import IngestionService
from memoryweave.services.retrieval import RetrievalService
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.qdrant import QdrantStore
from memoryweave.storage.tag_cache import TagCache

logger = logging.getLogger("memoryweave.mcp")


# ─────────────────────────────────────────────────────────────
# Shared application context (lazy-initialised once on first use)
# ─────────────────────────────────────────────────────────────

class AppContext:
    """Shared application context — passed to every tool handler."""
    postgres: PostgresStore
    qdrant: QdrantStore
    sparse_encoder: BM25SparseEncoder
    ingestion_service: IngestionService
    retrieval_service: RetrievalService


_ctx: Optional[AppContext] = None
_ctx_lock = asyncio.Lock()


async def _get_ctx() -> AppContext:
    global _ctx
    if _ctx is not None:
        return _ctx
    async with _ctx_lock:
        if _ctx is not None:
            return _ctx

        settings = get_settings()

        logging.basicConfig(
            level=settings.logging.level,
            format="%(asctime)s %(name)s %(levelname)s %(message)s",
            stream=sys.stderr,  # keep stdout clean for MCP protocol
        )
        logger.info("MemoryWeave MCP server starting")

        await run_migrations(settings.storage.postgres.dsn)

        postgres = PostgresStore(settings.storage.postgres)
        await postgres.connect()

        embedder = make_embedding_provider(settings.embedding)
        sparse_encoder = BM25SparseEncoder()

        qdrant = QdrantStore(settings.storage.qdrant, embedder.dimension)
        await qdrant.connect()

        idf_table = await postgres.load_idf_table()
        if idf_table:
            sparse_encoder.update_idf_table(idf_table)

        await postgres.seed_initial_tags()

        tag_cache = TagCache(ttl_seconds=settings.tags.cache_ttl_seconds)
        tag_cache.set_loader(postgres.load_full_tag_tree)
        reranker = CrossEncoderReranker(settings.reranker)
        llm = PipelineLLMProvider(settings.pipeline_llm)

        ingestion_service = IngestionService(
            settings=settings.ingestion,
            postgres=postgres,
            qdrant=qdrant,
            embedder=embedder,
            sparse_encoder=sparse_encoder,
            llm=llm,
            tag_cache=tag_cache,
        )

        retrieval_service = RetrievalService(
            settings=settings.retrieval,
            postgres=postgres,
            qdrant=qdrant,
            embedder=embedder,
            sparse_encoder=sparse_encoder,
            reranker=reranker,
        )

        ctx = AppContext()
        ctx.postgres = postgres
        ctx.qdrant = qdrant
        ctx.sparse_encoder = sparse_encoder
        ctx.ingestion_service = ingestion_service
        ctx.retrieval_service = retrieval_service
        _ctx = ctx
        logger.info("MemoryWeave MCP server ready")
        return _ctx


# ─────────────────────────────────────────────────────────────
# MCP server + tool definitions
# ─────────────────────────────────────────────────────────────

server: Server = Server("memoryweave")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="remember_turn",
            description=(
                "Record a conversation turn for long-term memory extraction. "
                "Call this for EVERY user message and EVERY assistant response — "
                "the memory system handles filtering and extraction automatically. "
                "Do not pre-filter; let the system decide what is worth storing. "
                "turn_index is optional and auto-increments if omitted."
            ),
            inputSchema={
                "type": "object",
                "required": ["user_id", "session_id", "role", "content"],
                "properties": {
                    "user_id":         {"type": "string"},
                    "session_id":      {"type": "string"},
                    "turn_index":      {"type": "integer", "description": "Optional — auto-increments if omitted"},
                    "role":            {"type": "string", "enum": ["user", "assistant", "system"]},
                    "content":         {"type": "string"},
                    "source_type":     {"type": "string", "description": "Optional — defaults to conversation"},
                    "source_mcp_tool": {"type": "string", "description": "If content came from an MCP tool, its name (e.g. brave_search)"},
                },
            },
        ),
        types.Tool(
            name="memory_retrieve",
            description=(
                "Search long-term memory for context relevant to the current query. "
                "Call this before responding to any substantive question about the user. "
                "Filtering by a tag automatically includes all sub-tags."
            ),
            inputSchema={
                "type": "object",
                "required": ["user_id", "query"],
                "properties": {
                    "user_id":         {"type": "string"},
                    "query":           {"type": "string", "description": "Natural language search query"},
                    "top_k":           {"type": "integer", "default": 10},
                    "tags":            {"type": "array", "items": {"type": "string"}, "description": "Filter to memories under these tag paths"},
                    "session_id":      {"type": "string", "description": "Current session ID — required to include session-scoped memories"},
                    "system_context":  {"type": "string", "description": "Current system/app (e.g. claude-code) — boosts memories tagged context.system.*"},
                    "include_invalid": {"type": "boolean", "default": False},
                },
            },
        ),
        types.Tool(
            name="memory_store",
            description=(
                "Store a new fact in long-term memory. Use when the user shares something that "
                "should be remembered across conversations. Resolve all pronouns and relative dates "
                "before storing. If the fact is an opinion or belief, set is_opinion=true. "
                "If it is critical identity info (like a name), set pinned=true."
            ),
            inputSchema={
                "type": "object",
                "required": ["user_id", "content"],
                "properties": {
                    "user_id":         {"type": "string"},
                    "content":         {"type": "string", "description": "Fully resolved fact — no pronouns, no relative dates"},
                    "importance":      {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                    "is_opinion":      {"type": "boolean", "default": False, "description": "True if this is a subjective belief or preference"},
                    "pinned":          {"type": "boolean", "default": False, "description": "True for critical identity facts — bypasses decay"},
                    "scope":           {"type": "string", "enum": ["global", "session"], "default": "global"},
                    "session_id":      {"type": "string"},
                    "source_type":     {"type": "string", "description": "How you learned this (conversation, mcp_tool, note, etc.)"},
                    "source_mcp_tool": {"type": "string", "description": "If obtained via an MCP tool, the tool name"},
                    "tags":            {"type": "array", "items": {"type": "string"}, "description": "Optional — pipeline assigns tags if omitted"},
                },
            },
        ),
        types.Tool(
            name="memory_context",
            description=(
                "Get a formatted context block for injecting into a system prompt at session start. "
                "Returns pinned memories, recent high-importance facts, and any pending clarification "
                "questions you should ask the user when natural. "
                "Call this once at the start of every session."
            ),
            inputSchema={
                "type": "object",
                "required": ["user_id"],
                "properties": {
                    "user_id":        {"type": "string"},
                    "session_id":     {"type": "string", "description": "Current session ID — used to include session-scoped memories"},
                    "system_context": {"type": "string", "description": "Current system/app context (e.g. claude-code, claude-desktop)"},
                    "max_tokens":     {"type": "integer", "default": 1500},
                },
            },
        ),
        types.Tool(
            name="memory_get",
            description="Fetch a specific memory by ID, including its full temporal history (previous versions and what it superseded).",
            inputSchema={
                "type": "object",
                "required": ["memory_id"],
                "properties": {
                    "memory_id":       {"type": "string", "description": "UUID of the memory"},
                    "include_history": {"type": "boolean", "default": False},
                },
            },
        ),
        types.Tool(
            name="memory_pin",
            description=(
                "Pin a memory so it is always included in context regardless of recency or query. "
                "Use for critical identity facts (name, occupation, key preferences) that should always be in context."
            ),
            inputSchema={
                "type": "object",
                "required": ["memory_id"],
                "properties": {
                    "memory_id": {"type": "string"},
                },
            },
        ),
        types.Tool(
            name="memory_unpin",
            description="Remove the pin from a memory, allowing it to be subject to normal temporal decay.",
            inputSchema={
                "type": "object",
                "required": ["memory_id"],
                "properties": {
                    "memory_id": {"type": "string"},
                },
            },
        ),
        types.Tool(
            name="memory_get_questions",
            description=(
                "Get clarification questions the memory system needs answered. "
                "These are ambiguities or gaps the system detected and could not resolve automatically. "
                "Ask them naturally during conversation when the topic comes up — do not read them as a list. "
                "After the user answers, call remember_turn with their answer."
            ),
            inputSchema={
                "type": "object",
                "required": ["user_id"],
                "properties": {
                    "user_id": {"type": "string"},
                    "limit":   {"type": "integer", "default": 5, "description": "Max pending questions to return"},
                },
            },
        ),
        types.Tool(
            name="conversation_search",
            description=(
                "Search raw conversation history. Use when the user asks about a specific past "
                "conversation or wants verbatim context (e.g. 'what exactly did I say about X?', "
                "'show me our conversation from last week')."
            ),
            inputSchema={
                "type": "object",
                "required": ["user_id", "query"],
                "properties": {
                    "user_id":    {"type": "string"},
                    "query":      {"type": "string"},
                    "session_id": {"type": "string", "description": "Restrict to a specific session"},
                    "date_from":  {"type": "string", "description": "ISO-8601 date — search from this date"},
                    "date_to":    {"type": "string", "description": "ISO-8601 date — search up to this date"},
                    "top_k":      {"type": "integer", "default": 10},
                },
            },
        ),
        types.Tool(
            name="memory_search_tags",
            description=(
                "Search the tag hierarchy by description. Returns matching tag paths and their memory counts. "
                "Use before memory_retrieve when you are unsure which tags apply."
            ),
            inputSchema={
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query":              {"type": "string"},
                    "include_deprecated": {"type": "boolean", "default": False},
                },
            },
        ),
        types.Tool(
            name="tag_create",
            description=(
                "Create a new tag in the hierarchy. The parent tag must already exist. "
                "Max depth is 5 levels. Do not create tags under source.* — that subtree is managed automatically."
            ),
            inputSchema={
                "type": "object",
                "required": ["path", "description"],
                "properties": {
                    "path":        {"type": "string", "description": "Full dot-notation path, e.g. person.preferences.music"},
                    "description": {"type": "string"},
                },
            },
        ),
        types.Tool(
            name="tag_merge",
            description=(
                "Merge one tag into another. All memories tagged with source_path are re-tagged with target_path. "
                "source_path is deprecated."
            ),
            inputSchema={
                "type": "object",
                "required": ["source_path", "target_path"],
                "properties": {
                    "source_path": {"type": "string"},
                    "target_path": {"type": "string"},
                },
            },
        ),
        types.Tool(
            name="tag_rename",
            description="Update a tag's description. Does not change the path — use tag_merge to consolidate tags.",
            inputSchema={
                "type": "object",
                "required": ["path", "description"],
                "properties": {
                    "path":        {"type": "string"},
                    "description": {"type": "string"},
                },
            },
        ),
    ]


# ─────────────────────────────────────────────────────────────
# Tool dispatch
# ─────────────────────────────────────────────────────────────

@server.call_tool()
async def call_tool(
    name: str, arguments: dict[str, Any]
) -> list[types.TextContent]:
    ctx = await _get_ctx()

    try:
        result = await dispatch(name, arguments, ctx)
    except Exception as exc:
        logger.exception("Tool %s raised", name)
        return [types.TextContent(type="text", text=f"Error: {exc}")]

    return [types.TextContent(type="text", text=result)]


async def dispatch(name: str, args: dict[str, Any], ctx: AppContext) -> str:
    if name == "remember_turn":
        return await tool_remember_turn(args, ctx)
    if name == "memory_retrieve":
        return await tool_memory_retrieve(args, ctx)
    if name == "memory_store":
        return await tool_memory_store(args, ctx)
    if name == "memory_context":
        return await tool_memory_context(args, ctx)
    if name == "memory_get":
        return await tool_memory_get(args, ctx)
    if name == "memory_pin":
        return await tool_memory_set_pin(args, ctx, pinned=True)
    if name == "memory_unpin":
        return await tool_memory_set_pin(args, ctx, pinned=False)
    if name == "memory_get_questions":
        return await tool_memory_get_questions(args, ctx)
    if name == "conversation_search":
        return await tool_conversation_search(args, ctx)
    if name == "memory_search_tags":
        return await tool_memory_search_tags(args, ctx)
    if name == "tag_create":
        return await tool_tag_create(args, ctx)
    if name == "tag_merge":
        return await tool_tag_merge(args, ctx)
    if name == "tag_rename":
        return await tool_tag_rename(args, ctx)
    raise ValueError(f"Unknown tool: {name!r}")


# ─────────────────────────────────────────────────────────────
# Tool implementations
# ─────────────────────────────────────────────────────────────

async def tool_remember_turn(args: dict[str, Any], ctx: AppContext) -> str:
    req = IngestTurnRequest(
        user_id=args["user_id"],
        session_id=args["session_id"],
        turn_index=args.get("turn_index"),
        role=args["role"],
        content=args["content"],
        source_type=args.get("source_type", "conversation"),
        source_mcp_tool=args.get("source_mcp_tool"),
    )
    response = await ctx.ingestion_service.enqueue_turn(req)
    if response.status == "done":
        return f"Turn recorded (skipped — low entropy or duplicate). job_id={response.id}"
    return f"Turn queued for extraction. job_id={response.id}"


async def tool_memory_retrieve(args: dict[str, Any], ctx: AppContext) -> str:
    filters: Optional[RetrieveFilters] = None
    if tags := args.get("tags"):
        filters = RetrieveFilters(tags=tags)

    response = await ctx.retrieval_service.retrieve(
        user_id=args["user_id"],
        query=args["query"],
        top_k=args.get("top_k", 10),
        filters=filters,
        include_invalid=args.get("include_invalid", False),
    )

    # Prepend session context section if session_id given and we have session memories
    session_id: Optional[str] = args.get("session_id")
    system_context: Optional[str] = args.get("system_context")
    block = response.context_block

    # Tag session / system hints as header
    header_parts: list[str] = []
    if session_id:
        header_parts.append(f"session_id: {session_id}")
    if system_context:
        header_parts.append(f"system_context: {system_context}")
    if header_parts:
        block = "[" + ", ".join(header_parts) + "]\n" + block

    return block


async def tool_memory_store(args: dict[str, Any], ctx: AppContext) -> str:
    """Ingest a single explicit fact as a synthetic 'user' turn so it goes
    through the full 5-stage pipeline: extraction → contradiction → tag → embed → store."""
    source_type = args.get("source_type", "conversation")
    source_mcp_tool: Optional[str] = args.get("source_mcp_tool")

    # Build enriched content that hints at importance/pinned for the extraction prompt
    content = args["content"]
    importance: float = args.get("importance", 0.5)
    is_opinion: bool = args.get("is_opinion", False)
    pinned: bool = args.get("pinned", False)

    # Prepend a declarative prefix so the extraction LLM sees strong signals
    if pinned:
        content = f"[REMEMBER — pinned identity fact] {content}"
    elif is_opinion:
        content = f"[OPINION/BELIEF] {content}"
    elif importance >= 0.8:
        content = f"[IMPORTANT] {content}"

    req = IngestTurnRequest(
        user_id=args["user_id"],
        session_id=args.get("session_id", "_direct"),
        role="user",
        content=content,
        source_type=source_type,
        source_mcp_tool=source_mcp_tool,
    )
    response = await ctx.ingestion_service.enqueue_turn(req)
    return f"Memory queued for extraction and storage. job_id={response.id}"


async def tool_memory_context(args: dict[str, Any], ctx: AppContext) -> str:
    user_id: str = args["user_id"]
    session_id: Optional[str] = args.get("session_id")
    system_context: Optional[str] = args.get("system_context")
    max_tokens: int = args.get("max_tokens", 1500)

    lines: list[str] = ["## Memory Context"]

    # ── Pinned memories ────────────────────────────────────────
    all_by_importance, _ = await ctx.postgres.list_memories(
        user_id=user_id,
        status="valid",
        sort="importance",
        page_size=25,
    )
    pinned = [m for m in all_by_importance if m.pinned]
    if pinned:
        lines.append("\n### Pinned Facts")
        for m in pinned:
            tag_str = ", ".join(m.tags) if m.tags else ""
            lines.append(f"- {m.content}" + (f"  [{tag_str}]" if tag_str else ""))

    # ── Recent high-importance memories ──────────────────────
    recent = [m for m in all_by_importance if not m.pinned and m.importance >= 0.5][:10]
    if recent:
        lines.append("\n### Recent High-Importance Facts")
        for m in recent:
            lines.append(f"- {m.content}")

    # ── Session-scoped memories from this session ─────────────
    if session_id:
        from memoryweave.models import MemoryScope
        recent_turns, _ = await ctx.postgres.list_memories(
            user_id=user_id,
            status="valid",
            sort="recent",
            page_size=20,
        )
        session_mems = [
            m for m in recent_turns
            if m.scope == MemoryScope.SESSION and m.session_id == session_id
        ]
        if session_mems:
            lines.append("\n### Created This Session")
            for m in session_mems:
                lines.append(f"- {m.content}")

    # ── System context boost hint ─────────────────────────────
    if system_context:
        lines.append(f"\n### Active System Context\n- {system_context}")

    # ── Pending clarification questions ──────────────────────
    questions = await ctx.postgres.get_pending_questions(user_id)
    if questions:
        lines.append("\n### Questions to Ask When Natural")
        for q in questions[:5]:
            lines.append(f"- {q.question}")
        lines.append(
            "\n(Ask these naturally during conversation — not as a list. "
            "After the user answers, call remember_turn with their reply.)"
        )

    block = "\n".join(lines)

    # Rough token budget: ~4 chars per token
    if len(block) > max_tokens * 4:
        block = block[: max_tokens * 4] + "\n...[truncated]"

    return block


async def tool_memory_get(args: dict[str, Any], ctx: AppContext) -> str:
    memory_id = UUID(args["memory_id"])
    include_history: bool = args.get("include_history", False)

    memory = await ctx.postgres.get_memory(memory_id)
    if memory is None:
        return f"Memory {memory_id} not found."

    lines = [
        f"ID: {memory.id}",
        f"Content: {memory.content}",
        f"Type: {memory.memory_type}",
        f"Category: {memory.memory_category}",
        f"Status: {memory.epistemological_status}",
        f"Scope: {memory.scope}",
        f"Importance: {memory.importance:.2f}",
        f"Pinned: {memory.pinned}",
        f"Tags: {', '.join(memory.tags) if memory.tags else 'none'}",
        f"Valid from: {memory.t_valid_start.date()} to {memory.t_valid_end.date() if memory.t_valid_end else 'present'}",
        f"Source: {memory.source_type}" + (f" ({memory.source_mcp_tool})" if memory.source_mcp_tool else ""),
    ]

    if include_history:
        history = await ctx.postgres.get_memory_history(memory_id)
        if len(history) > 1:
            lines.append(f"\nHistory ({len(history)} versions):")
            for h in history:
                valid_end = h.t_valid_end.date() if h.t_valid_end else "present"
                lines.append(f"  [{h.t_valid_start.date()} → {valid_end}] {h.content}")

    return "\n".join(lines)


async def tool_memory_set_pin(
    args: dict[str, Any], ctx: AppContext, *, pinned: bool
) -> str:
    memory_id = UUID(args["memory_id"])
    patch = MemoryPatch(pinned=pinned)
    updated = await ctx.postgres.patch_memory(memory_id, patch)
    if updated is None:
        return f"Memory {memory_id} not found."
    status = "pinned" if pinned else "unpinned"
    return f"Memory {memory_id} {status}."


async def tool_memory_get_questions(args: dict[str, Any], ctx: AppContext) -> str:
    user_id: str = args["user_id"]
    limit: int = args.get("limit", 5)

    questions = await ctx.postgres.get_pending_questions(user_id)
    questions = questions[:limit]

    if not questions:
        return "No pending clarification questions."

    # Mark each as presented
    for q in questions:
        await ctx.postgres.mark_question_presented(q.id)

    lines = [f"Pending questions ({len(questions)}):"]
    for i, q in enumerate(questions, 1):
        priority_hint = f" [{q.priority.value}]" if q.priority.value != "normal" else ""
        lines.append(f"{i}. {q.question}{priority_hint}")
    lines.append(
        "\nAsk these naturally during conversation — not as a list. "
        "After the user answers, call remember_turn with their reply."
    )
    return "\n".join(lines)


async def tool_conversation_search(args: dict[str, Any], ctx: AppContext) -> str:
    user_id: str = args["user_id"]
    query: str = args["query"]
    session_id: Optional[str] = args.get("session_id")
    date_from: Optional[str] = args.get("date_from")
    date_to: Optional[str] = args.get("date_to")
    top_k: int = args.get("top_k", 10)

    # Full-text search against the episodic log using tsvector/tsquery
    conditions: list[str] = ["user_id = (SELECT id FROM users WHERE external_id = $1)"]
    params: list[Any] = [user_id]
    idx = 2

    if session_id:
        conditions.append(f"session_id = ${idx}")
        params.append(session_id)
        idx += 1

    if date_from:
        conditions.append(f"timestamp >= ${idx}::timestamptz")
        params.append(date_from)
        idx += 1

    if date_to:
        conditions.append(f"timestamp <= ${idx}::timestamptz")
        params.append(date_to)
        idx += 1

    # Text search via plainto_tsquery
    conditions.append(f"to_tsvector('english', content) @@ plainto_tsquery('english', ${idx})")
    params.append(query)
    idx += 1

    where_clause = " AND ".join(conditions)
    sql = (
        f"SELECT role, content, session_id, timestamp, turn_index "
        f"FROM episodic_log WHERE {where_clause} "
        f"ORDER BY ts_rank(to_tsvector('english', content), plainto_tsquery('english', ${idx - 1})) DESC "
        f"LIMIT ${idx}"
    )
    params.append(top_k)

    async with ctx.postgres.acquire() as conn:
        rows = await conn.fetch(sql, *params)

    if not rows:
        return f"No conversation history found matching '{query}'."

    lines = [f"Conversation search results for '{query}' ({len(rows)} turns):"]
    for row in rows:
        ts = row["timestamp"].strftime("%Y-%m-%d %H:%M") if row["timestamp"] else "?"
        lines.append(f"\n[{ts}] [{row['session_id']}] {row['role'].capitalize()}:")
        lines.append(row["content"])
    return "\n".join(lines)


async def tool_memory_search_tags(args: dict[str, Any], ctx: AppContext) -> str:
    query: str = args["query"].lower()
    include_deprecated: bool = args.get("include_deprecated", False)

    tree = await ctx.postgres.load_full_tag_tree()
    query_words = set(query.split())

    matches: list[tuple[int, str, str, int]] = []  # (score, path, description, count)
    for path, node in tree.nodes.items():
        if node.is_deprecated and not include_deprecated:
            continue

        node_text = (node.path + " " + node.description).lower()
        node_words = set(node_text.split())

        # Score by word overlap (simple relevance heuristic)
        overlap = len(query_words & node_words)
        if overlap > 0 or query in node_text:
            score = overlap + (2 if query in node.path.lower() else 0)
            matches.append((score, path, node.description, node.memory_count))

    matches.sort(key=lambda x: x[0], reverse=True)
    top = matches[:15]

    if not top:
        return f"No tags found matching '{query}'."

    lines = [f"Tags matching '{query}':"]
    for _, path, description, count in top:
        lines.append(f"  {path}  ({count} memories)  — {description}")
    return "\n".join(lines)


async def tool_tag_create(args: dict[str, Any], ctx: AppContext) -> str:
    path: str = args["path"]
    description: str = args["description"]

    # Block protected subtrees
    if path.startswith("source.") or path.startswith("context.system."):
        return (
            f"Cannot create tags under source.* or context.system.* — "
            f"those subtrees are managed automatically by the pipeline."
        )

    depth = path.count(".")
    if depth >= 5:
        return f"Tag path depth {depth + 1} exceeds the maximum of 5 levels."

    # Verify parent exists
    if "." in path:
        parent = path.rsplit(".", 1)[0]
        existing = await ctx.postgres.get_tag_node(parent)
        if existing is None:
            return f"Parent tag '{parent}' does not exist. Create it first."

    result = await ctx.postgres.create_tag(path=path, description=description)
    return f"Tag created: {result['path']} — {description}"


async def tool_tag_merge(args: dict[str, Any], ctx: AppContext) -> str:
    source_path: str = args["source_path"]
    target_path: str = args["target_path"]

    # Block protected subtrees
    for p in (source_path, target_path):
        if p.startswith("source") or p.startswith("context.system"):
            return f"Cannot merge source.* or context.system.* tags — managed automatically."

    # Verify both exist
    source = await ctx.postgres.get_tag_node(source_path)
    target = await ctx.postgres.get_tag_node(target_path)
    if source is None:
        return f"Source tag '{source_path}' not found."
    if target is None:
        return f"Target tag '{target_path}' not found."

    reassigned = await ctx.postgres.merge_tag(source_path, target_path)
    return (
        f"Merged '{source_path}' → '{target_path}'. "
        f"{reassigned} memories re-tagged. '{source_path}' is now deprecated."
    )


async def tool_tag_rename(args: dict[str, Any], ctx: AppContext) -> str:
    path: str = args["path"]
    description: str = args["description"]

    updated = await ctx.postgres.update_tag(path=path, description=description)
    if updated is None:
        return f"Tag '{path}' not found."
    return f"Tag '{path}' description updated."


# ─────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────

async def main() -> None:
    async with stdio_server() as (read_stream, write_stream):
        rs: MemoryObjectReceiveStream[SessionMessage | Exception] = read_stream
        ws: MemoryObjectSendStream[SessionMessage] = write_stream
        await server.run(
            rs,
            ws,
            server.create_initialization_options(),
        )


if __name__ == "__main__":
    asyncio.run(main())
