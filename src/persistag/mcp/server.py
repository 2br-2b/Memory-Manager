"""
PersisTag MCP server — built with FastMCP.

Runs as a subprocess over stdio:
    python -m persistag.mcp.server

Any MCP-compatible host (Claude Desktop, Claude Code, Cursor, N8n) connects
identically. All 14 tools are exposed. The server reads PERSISTAG_* env vars
and connects directly to Postgres + Qdrant (no FastAPI HTTP layer).
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Optional
from uuid import UUID

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import Tool

from persistag.config import get_settings
from persistag.llm.pipeline import PipelineLLMProvider
from persistag.migrations import run_migrations
from persistag.models import (
    IngestTurnRequest,
    JobStatus,
    MemoryFilterStatus,
    MemoryPatch,
    MemoryScope,
    MemorySortOrder,
    RetrieveFilters,
    TurnRole,
)
from persistag.processing.embedding import make_embedding_provider
from persistag.processing.reranker import CrossEncoderReranker
from persistag.processing.sparse import BM25SparseEncoder
from persistag.services.ingestion import IngestionService
from persistag.services.retrieval import RetrievalService
from persistag.storage.postgres import PostgresStore
from persistag.storage.qdrant import QdrantStore
from persistag.storage.tag_cache import TagCache

logger = logging.getLogger("persistag.mcp")

mcp = FastMCP(
    "persistag",
    streamable_http_path="/sse",
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ─────────────────────────────────────────────────────────────
# Shared application context (lazy-initialised once on first use)
# ─────────────────────────────────────────────────────────────

class AppContext:
    postgres: PostgresStore
    qdrant: QdrantStore
    sparse_encoder: BM25SparseEncoder
    ingestion_service: IngestionService
    retrieval_service: RetrievalService
    bound_user_id: Optional[str]  # resolved from PERSISTAG_MCP__API_KEY at startup


_ctx: Optional[AppContext] = None
_ctx_lock = asyncio.Lock()


async def _get_ctx() -> AppContext:
    global _ctx
    existing = _ctx
    if existing is not None:
        return existing
    async with _ctx_lock:
        existing = _ctx
        if existing is not None:
            return existing

        settings = get_settings()

        logging.basicConfig(
            level=settings.logging.level,
            format="%(asctime)s %(name)s %(levelname)s %(message)s",
            stream=sys.stderr,  # keep stdout clean for MCP protocol
        )
        logger.info("PersisTag MCP server starting")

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
        # Resolve bound user from the MCP API key (if configured)
        bound_user_id: Optional[str] = None
        if settings.mcp.api_key:
            from persistag.auth import hash_key
            record = await postgres.validate_api_key(hash_key(settings.mcp.api_key))
            if record is None:
                raise RuntimeError(
                    "PERSISTAG_MCP__API_KEY is set but does not match any active key in the database."
                )
            bound_user_id = record.user_id
        ctx.bound_user_id = bound_user_id
        _ctx = ctx
        logger.info("PersisTag MCP server ready")
        return _ctx


# ─────────────────────────────────────────────────────────────
# Testable tool implementations
# All accept (args: dict[str, Any], ctx: AppContext) → str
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
    if response.status == JobStatus.DONE:
        return f"Turn recorded (skipped — low entropy or duplicate). job_id={response.id}"
    return f"Turn queued for extraction. job_id={response.id}"


async def tool_memory_retrieve(args: dict[str, Any], ctx: AppContext) -> str:
    tags: Optional[list[str]] = args.get("tags")
    filters: Optional[RetrieveFilters] = RetrieveFilters(tags=tags) if tags else None
    session_id: Optional[str] = args.get("session_id")
    system_context: Optional[str] = args.get("system_context")

    response = await ctx.retrieval_service.retrieve(
        user_id=args["user_id"],
        query=args["query"],
        top_k=args.get("top_k", 10),
        filters=filters,
        include_invalid=args.get("include_invalid", False),
    )

    block = response.context_block
    header_parts: list[str] = []
    if session_id:
        header_parts.append(f"session_id: {session_id}")
    if system_context:
        header_parts.append(f"system_context: {system_context}")
    if header_parts:
        block = "[" + ", ".join(header_parts) + "]\n" + block

    return block


async def tool_memory_store(args: dict[str, Any], ctx: AppContext) -> str:
    content: str = args["content"]
    pinned: bool = args.get("pinned", False)
    is_opinion: bool = args.get("is_opinion", False)
    importance: float = args.get("importance", 0.5)

    text = content
    if pinned:
        text = f"[REMEMBER — pinned identity fact] {content}"
    elif is_opinion:
        text = f"[OPINION/BELIEF] {content}"
    elif importance >= 0.8:
        text = f"[IMPORTANT] {content}"

    req = IngestTurnRequest(
        user_id=args["user_id"],
        session_id=args.get("session_id") or "_direct",
        role=TurnRole.USER,
        content=text,
        source_type=args.get("source_type") or "conversation",
        source_mcp_tool=args.get("source_mcp_tool"),
    )
    response = await ctx.ingestion_service.enqueue_turn(req)
    return f"Memory queued for extraction and storage. job_id={response.id}"


async def tool_memory_context(args: dict[str, Any], ctx: AppContext) -> str:
    user_id: str = args["user_id"]
    session_id: Optional[str] = args.get("session_id")
    system_context: Optional[str] = args.get("system_context")
    max_tokens: int = args.get("max_tokens", 1500)

    lines: list[str] = ["## Memory Context"]

    all_by_importance, _ = await ctx.postgres.list_memories(
        user_id=user_id,
        status=MemoryFilterStatus.VALID,
        sort=MemorySortOrder.IMPORTANCE,
        page_size=25,
    )
    pinned = [m for m in all_by_importance if m.pinned]
    if pinned:
        lines.append("\n### Pinned Facts")
        for m in pinned:
            tag_str = ", ".join(m.tags) if m.tags else ""
            lines.append(f"- {m.content}" + (f"  [{tag_str}]" if tag_str else ""))

    recent = [m for m in all_by_importance if not m.pinned and m.importance >= 0.5][:10]
    if recent:
        lines.append("\n### Recent High-Importance Facts")
        for m in recent:
            lines.append(f"- {m.content}")

    if session_id:
        recent_turns, _ = await ctx.postgres.list_memories(
            user_id=user_id,
            status=MemoryFilterStatus.VALID,
            sort=MemorySortOrder.RECENT,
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

    if system_context:
        lines.append(f"\n### Active System Context\n- {system_context}")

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
    if len(block) > max_tokens * 4:
        block = block[: max_tokens * 4] + "\n...[truncated]"
    return block


async def tool_memory_get(args: dict[str, Any], ctx: AppContext) -> str:
    uid = UUID(args["memory_id"])
    memory = await ctx.postgres.get_memory(uid)
    if memory is None:
        return f"Memory {args['memory_id']} not found."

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

    if args.get("include_history"):
        history = await ctx.postgres.get_memory_history(uid)
        if len(history) > 1:
            lines.append(f"\nHistory ({len(history)} versions):")
            for h in history:
                valid_end = h.t_valid_end.date() if h.t_valid_end else "present"
                lines.append(f"  [{h.t_valid_start.date()} → {valid_end}] {h.content}")

    return "\n".join(lines)


async def tool_memory_set_pin(args: dict[str, Any], ctx: AppContext, *, pinned: bool) -> str:
    uid = UUID(args["memory_id"])
    updated = await ctx.postgres.patch_memory(uid, MemoryPatch(pinned=pinned))
    if updated is None:
        return f"Memory {args['memory_id']} not found."
    action = "pinned" if pinned else "unpinned"
    return f"Memory {args['memory_id']} {action}."


async def tool_memory_get_questions(args: dict[str, Any], ctx: AppContext) -> str:
    limit: int = args.get("limit", 5)
    questions = await ctx.postgres.get_pending_questions(args["user_id"])
    questions = questions[:limit]

    if not questions:
        return "No pending clarification questions."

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
    rows = await ctx.postgres.search_conversations(
        user_id=args["user_id"],
        query=args["query"],
        session_id=args.get("session_id"),
        date_from=args.get("date_from"),
        date_to=args.get("date_to"),
        top_k=args.get("top_k", 10),
    )

    query = args["query"]
    if not rows:
        return f"No conversation history found matching '{query}'."

    lines = [f"Conversation search results for '{query}' ({len(rows)} turns):"]
    for row in rows:
        from datetime import datetime as _dt
        raw_ts = row.get("timestamp")
        ts = raw_ts.strftime("%Y-%m-%d %H:%M") if isinstance(raw_ts, _dt) else "?"
        lines.append(f"\n[{ts}] [{row['session_id']}] {str(row['role']).capitalize()}:")
        lines.append(str(row["content"]))
    return "\n".join(lines)


async def tool_memory_search_tags(args: dict[str, Any], ctx: AppContext) -> str:
    include_deprecated: bool = args.get("include_deprecated", False)
    query: str = args["query"]
    tree = await ctx.postgres.load_full_tag_tree()
    query_lower = query.lower()
    query_words = set(query_lower.split())

    matches: list[tuple[int, str, str, int]] = []
    for path, node in tree.nodes.items():
        if node.is_deprecated and not include_deprecated:
            continue
        node_text = (node.path + " " + node.description).lower()
        node_words = set(node_text.split())
        overlap = len(query_words & node_words)
        if overlap > 0 or query_lower in node_text:
            score = overlap + (2 if query_lower in node.path.lower() else 0)
            matches.append((score, path, node.description, node.memory_count))

    matches.sort(key=lambda x: x[0], reverse=True)
    top = matches[:15]

    if not top:
        return f"No tags found matching '{query}'."

    lines = [f"Tags matching '{query}':"]
    for _, path, description, count in top:
        lines.append(f"  {path}  ({count} memories)  — {description}")
    return "\n".join(lines)


async def tool_memory_list_tags(args: dict[str, Any], ctx: AppContext) -> str:
    include_deprecated: bool = args.get("include_deprecated", False)
    root: Optional[str] = args.get("root")
    tree = await ctx.postgres.load_full_tag_tree()

    nodes = [
        node
        for path, node in sorted(tree.nodes.items())
        if (include_deprecated or not node.is_deprecated)
        and (root is None or path == root or path.startswith(root + "."))
    ]

    if not nodes:
        return "No tags found."

    lines = [f"Tags ({len(nodes)}):"]
    for node in nodes:
        indent = "  " * node.depth
        deprecated_marker = " [deprecated]" if node.is_deprecated else ""
        desc = f"  — {node.description}" if node.description else ""
        lines.append(f"{indent}{node.path}  ({node.memory_count} memories){deprecated_marker}{desc}")
    return "\n".join(lines)


async def tool_tag_create(args: dict[str, Any], ctx: AppContext) -> str:
    path: str = args["path"]
    description: str = args.get("description", "")

    if path.startswith("source.") or path.startswith("context.system."):
        return (
            "Cannot create tags under source.* or context.system.* — "
            "those subtrees are managed automatically by the pipeline."
        )

    depth = path.count(".")
    if depth >= 5:
        return f"Tag path depth {depth + 1} exceeds the maximum of 5 levels."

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

    for p in (source_path, target_path):
        if p.startswith("source") or p.startswith("context.system"):
            return "Cannot merge source.* or context.system.* tags — managed automatically."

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
    updated = await ctx.postgres.update_tag(path=args["path"], description=args.get("description", ""))
    if updated is None:
        return f"Tag '{args['path']}' not found."
    return f"Tag '{args['path']}' description updated."


# ─────────────────────────────────────────────────────────────
# Dispatch table + list_tools (for unit testing)
# ─────────────────────────────────────────────────────────────

_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "remember_turn",
        "description": (
            "Record a conversation turn for long-term memory extraction. "
            "Call this for EVERY user message and EVERY assistant response — "
            "the memory system handles filtering and extraction automatically."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "role": {"type": "string", "enum": ["user", "assistant", "system"]},
                "content": {"type": "string"},
                "turn_index": {"type": "integer"},
                "source_type": {"type": "string"},
                "source_mcp_tool": {"type": "string"},
            },
            "required": ["session_id", "role", "content"],
        },
    },
    {
        "name": "memory_retrieve",
        "description": (
            "Search long-term memory for context relevant to the current query. "
            "Call this before responding to any substantive question about the user."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "top_k": {"type": "integer"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "session_id": {"type": "string"},
                "system_context": {"type": "string"},
                "include_invalid": {"type": "boolean"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_store",
        "description": (
            "Store a new fact in long-term memory. "
            "Resolve all pronouns and relative dates before storing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string"},
                "importance": {"type": "number"},
                "is_opinion": {"type": "boolean"},
                "pinned": {"type": "boolean"},
                "session_id": {"type": "string"},
                "source_type": {"type": "string"},
                "source_mcp_tool": {"type": "string"},
            },
            "required": ["content"],
        },
    },
    {
        "name": "memory_context",
        "description": (
            "Get a formatted context block for injecting into a system prompt at session start. "
            "Returns pinned memories, recent high-importance facts, and pending clarification questions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "system_context": {"type": "string"},
                "max_tokens": {"type": "integer"},
            },
            "required": [],
        },
    },
    {
        "name": "memory_get",
        "description": "Fetch a specific memory by ID, including its full temporal history.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"},
                "include_history": {"type": "boolean"},
            },
            "required": ["memory_id"],
        },
    },
    {
        "name": "memory_pin",
        "description": (
            "Pin a memory so it is always included in context regardless of recency or query. "
            "Use for critical identity facts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"memory_id": {"type": "string"}},
            "required": ["memory_id"],
        },
    },
    {
        "name": "memory_unpin",
        "description": "Remove the pin from a memory, allowing normal temporal decay.",
        "inputSchema": {
            "type": "object",
            "properties": {"memory_id": {"type": "string"}},
            "required": ["memory_id"],
        },
    },
    {
        "name": "memory_get_questions",
        "description": (
            "Get clarification questions the memory system needs answered. "
            "Ask them naturally during conversation when the topic comes up."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer"},
            },
            "required": [],
        },
    },
    {
        "name": "conversation_search",
        "description": (
            "Search raw conversation history. "
            "Use when the user asks about a specific past conversation or wants verbatim context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "session_id": {"type": "string"},
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "top_k": {"type": "integer"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_search_tags",
        "description": (
            "Search the tag hierarchy by description. "
            "Use before memory_retrieve when you are unsure which tags apply."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "include_deprecated": {"type": "boolean"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "tag_create",
        "description": (
            "Create a new tag in the hierarchy. "
            "The parent tag must already exist. Max depth is 5 levels."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "tag_merge",
        "description": "Merge one tag into another. All memories re-tagged; source deprecated.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_path": {"type": "string"},
                "target_path": {"type": "string"},
            },
            "required": ["source_path", "target_path"],
        },
    },
    {
        "name": "tag_rename",
        "description": "Update a tag's description.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "memory_list_tags",
        "description": (
            "List all tags in the hierarchy with memory counts. "
            "Returns the full tag tree ordered by path. "
            "Optionally filter to a subtree using the root parameter."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "include_deprecated": {"type": "boolean"},
                "root": {"type": "string"},
            },
            "required": [],
        },
    },
]


async def list_tools() -> list[Tool]:
    """Return all tool definitions as MCP Tool objects. Used by tests."""
    return [
        Tool(
            name=t["name"],
            description=t["description"],
            inputSchema=t["inputSchema"],
        )
        for t in _TOOL_SCHEMAS
    ]


async def dispatch(tool_name: str, args: dict[str, Any], ctx: AppContext) -> Any:
    """Route a tool call to its implementation. Used by tests."""
    match tool_name:
        case "remember_turn":
            return await tool_remember_turn(args, ctx)
        case "memory_retrieve":
            return await tool_memory_retrieve(args, ctx)
        case "memory_store":
            return await tool_memory_store(args, ctx)
        case "memory_context":
            return await tool_memory_context(args, ctx)
        case "memory_get":
            return await tool_memory_get(args, ctx)
        case "memory_pin":
            return await tool_memory_set_pin(args, ctx, pinned=True)
        case "memory_unpin":
            return await tool_memory_set_pin(args, ctx, pinned=False)
        case "memory_get_questions":
            return await tool_memory_get_questions(args, ctx)
        case "conversation_search":
            return await tool_conversation_search(args, ctx)
        case "memory_search_tags":
            return await tool_memory_search_tags(args, ctx)
        case "memory_list_tags":
            return await tool_memory_list_tags(args, ctx)
        case "tag_create":
            return await tool_tag_create(args, ctx)
        case "tag_merge":
            return await tool_tag_merge(args, ctx)
        case "tag_rename":
            return await tool_tag_rename(args, ctx)
        case _:
            raise ValueError(f"Unknown tool: {tool_name}")


# ─────────────────────────────────────────────────────────────
# MCP tool decorators (thin wrappers around tool_* functions)
# ─────────────────────────────────────────────────────────────

def _resolve_user_id(ctx: AppContext) -> str:
    """Return the bound user_id from the MCP API key."""
    if ctx.bound_user_id is None:
        raise ValueError(
            "PERSISTAG_MCP__API_KEY is not configured. "
            "Set it to a DB-issued pt- key so the MCP server knows which user to act as."
        )
    return ctx.bound_user_id

@mcp.tool()
async def remember_turn(
    session_id: str,
    role: TurnRole,
    content: str,
    turn_index: Optional[int] = None,
    source_type: str = "conversation",
    source_mcp_tool: Optional[str] = None,
) -> str:
    """Record a conversation turn for long-term memory extraction.

    Call this for EVERY user message and EVERY assistant response —
    the memory system handles filtering and extraction automatically.
    Do not pre-filter; let the system decide what is worth storing.
    turn_index is optional and auto-increments if omitted.

    role must be one of: user, assistant, system.
    """
    ctx = await _get_ctx()
    return await tool_remember_turn(
        {
            "user_id": _resolve_user_id(ctx), "session_id": session_id, "role": role,
            "content": content, "turn_index": turn_index,
            "source_type": source_type, "source_mcp_tool": source_mcp_tool,
        },
        ctx,
    )


@mcp.tool()
async def memory_retrieve(
    query: str,
    top_k: int = 10,
    tags: Optional[list[str]] = None,
    session_id: Optional[str] = None,
    system_context: Optional[str] = None,
    include_invalid: bool = False,
) -> str:
    """Search long-term memory for context relevant to the current query.

    Call this before responding to any substantive question about the user.
    Filtering by a tag automatically includes all sub-tags.

    tags: filter to memories under these tag paths.
    session_id: required to include session-scoped memories.
    system_context: current system/app (e.g. claude-code) — boosts memories tagged context.system.*.
    """
    ctx = await _get_ctx()
    return await tool_memory_retrieve(
        {
            "user_id": _resolve_user_id(ctx), "query": query, "top_k": top_k,
            "tags": tags, "session_id": session_id,
            "system_context": system_context, "include_invalid": include_invalid,
        },
        ctx,
    )


@mcp.tool()
async def memory_store(
    content: str,
    importance: float = 0.5,
    is_opinion: bool = False,
    pinned: bool = False,
    session_id: Optional[str] = None,
    source_type: Optional[str] = None,
    source_mcp_tool: Optional[str] = None,
) -> str:
    """Store a new fact in long-term memory.

    Use when the user shares something that should be remembered across conversations.
    Resolve all pronouns and relative dates before storing.
    If the fact is an opinion or belief, set is_opinion=true.
    If it is critical identity info (like a name), set pinned=true.

    content: fully resolved fact — no pronouns, no relative dates.
    importance: 0.0–1.0, default 0.5.
    """
    ctx = await _get_ctx()
    return await tool_memory_store(
        {
            "user_id": _resolve_user_id(ctx), "content": content, "importance": importance,
            "is_opinion": is_opinion, "pinned": pinned, "session_id": session_id,
            "source_type": source_type, "source_mcp_tool": source_mcp_tool,
        },
        ctx,
    )


@mcp.tool()
async def memory_context(
    session_id: Optional[str] = None,
    system_context: Optional[str] = None,
    max_tokens: int = 1500,
) -> str:
    """Get a formatted context block for injecting into a system prompt at session start.

    Returns pinned memories, recent high-importance facts, and any pending clarification
    questions you should ask the user when natural.
    Call this once at the start of every session.
    """
    ctx = await _get_ctx()
    return await tool_memory_context(
        {"user_id": _resolve_user_id(ctx), "session_id": session_id, "system_context": system_context, "max_tokens": max_tokens},
        ctx,
    )


@mcp.tool()
async def memory_get(
    memory_id: str,
    include_history: bool = False,
) -> str:
    """Fetch a specific memory by ID, including its full temporal history.

    memory_id: UUID of the memory.
    include_history: if true, returns previous versions and what it superseded.
    """
    ctx = await _get_ctx()
    return await tool_memory_get({"memory_id": memory_id, "include_history": include_history}, ctx)


@mcp.tool()
async def memory_pin(memory_id: str) -> str:
    """Pin a memory so it is always included in context regardless of recency or query.

    Use for critical identity facts (name, occupation, key preferences) that should always be in context.
    """
    ctx = await _get_ctx()
    return await tool_memory_set_pin({"memory_id": memory_id}, ctx, pinned=True)


@mcp.tool()
async def memory_unpin(memory_id: str) -> str:
    """Remove the pin from a memory, allowing it to be subject to normal temporal decay."""
    ctx = await _get_ctx()
    return await tool_memory_set_pin({"memory_id": memory_id}, ctx, pinned=False)


@mcp.tool()
async def memory_get_questions(limit: int = 5) -> str:
    """Get clarification questions the memory system needs answered.

    These are ambiguities or gaps the system detected and could not resolve automatically.
    Ask them naturally during conversation when the topic comes up — do not read them as a list.
    After the user answers, call remember_turn with their answer.
    """
    ctx = await _get_ctx()
    return await tool_memory_get_questions({"user_id": _resolve_user_id(ctx), "limit": limit}, ctx)


@mcp.tool()
async def conversation_search(
    query: str,
    session_id: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
    top_k: int = 10,
) -> str:
    """Search raw conversation history.

    Use when the user asks about a specific past conversation or wants verbatim context
    (e.g. 'what exactly did I say about X?', 'show me our conversation from last week').

    date_from / date_to: ISO-8601 dates to narrow the search window.
    session_id: restrict to a specific session.
    """
    ctx = await _get_ctx()
    return await tool_conversation_search(
        {
            "user_id": _resolve_user_id(ctx), "query": query, "session_id": session_id,
            "date_from": date_from, "date_to": date_to, "top_k": top_k,
        },
        ctx,
    )


@mcp.tool()
async def memory_search_tags(query: str, include_deprecated: bool = False) -> str:
    """Search the tag hierarchy by description.

    Returns matching tag paths and their memory counts.
    Use before memory_retrieve when you are unsure which tags apply.
    """
    ctx = await _get_ctx()
    return await tool_memory_search_tags({"query": query, "include_deprecated": include_deprecated}, ctx)


@mcp.tool()
async def memory_list_tags(
    include_deprecated: bool = False,
    root: Optional[str] = None,
) -> str:
    """List all tags in the hierarchy with memory counts.

    Returns the full tag tree ordered by path.
    root: if provided, only return tags under this path (e.g. 'person').
    include_deprecated: set true to also show deprecated/merged tags.
    """
    ctx = await _get_ctx()
    return await tool_memory_list_tags({"include_deprecated": include_deprecated, "root": root}, ctx)


@mcp.tool()
async def tag_create(path: str, description: str) -> str:
    """Create a new tag in the hierarchy.

    The parent tag must already exist. Max depth is 5 levels.
    Do not create tags under source.* or context.system.* — those subtrees are managed automatically.

    path: full dot-notation path, e.g. person.preferences.music.
    """
    ctx = await _get_ctx()
    return await tool_tag_create({"path": path, "description": description}, ctx)


@mcp.tool()
async def tag_merge(source_path: str, target_path: str) -> str:
    """Merge one tag into another.

    All memories tagged with source_path are re-tagged with target_path.
    source_path is then deprecated.
    Cannot merge source.* or context.system.* tags.
    """
    ctx = await _get_ctx()
    return await tool_tag_merge({"source_path": source_path, "target_path": target_path}, ctx)


@mcp.tool()
async def tag_rename(path: str, description: str) -> str:
    """Update a tag's description.

    Does not change the path — use tag_merge to consolidate tags.
    """
    ctx = await _get_ctx()
    return await tool_tag_rename({"path": path, "description": description}, ctx)


# ─────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="stdio")
