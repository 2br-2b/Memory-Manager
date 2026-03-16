"""
MemoryWeave MCP server — built with FastMCP.

Runs as a subprocess over stdio:
    python -m memoryweave.mcp.server

Any MCP-compatible host (Claude Desktop, Claude Code, Cursor, N8n) connects
identically. All 14 tools are exposed. The server reads MEMORYWEAVE_* env vars
and connects directly to Postgres + Qdrant (no FastAPI HTTP layer).
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Literal, Optional
from uuid import UUID

from mcp.server.fastmcp import FastMCP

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

from mcp.server.transport_security import TransportSecuritySettings

mcp = FastMCP(
    "memoryweave",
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
# Tools
# ─────────────────────────────────────────────────────────────

@mcp.tool()
async def remember_turn(
    user_id: str,
    session_id: str,
    role: Literal["user", "assistant", "system"],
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
    req = IngestTurnRequest(
        user_id=user_id,
        session_id=session_id,
        turn_index=turn_index,
        role=role,
        content=content,
        source_type=source_type,
        source_mcp_tool=source_mcp_tool,
    )
    response = await ctx.ingestion_service.enqueue_turn(req)
    if response.status == "done":
        return f"Turn recorded (skipped — low entropy or duplicate). job_id={response.id}"
    return f"Turn queued for extraction. job_id={response.id}"


@mcp.tool()
async def memory_retrieve(
    user_id: str,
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
    filters: Optional[RetrieveFilters] = RetrieveFilters(tags=tags) if tags else None

    response = await ctx.retrieval_service.retrieve(
        user_id=user_id,
        query=query,
        top_k=top_k,
        filters=filters,
        include_invalid=include_invalid,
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


@mcp.tool()
async def memory_store(
    user_id: str,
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

    text = content
    if pinned:
        text = f"[REMEMBER — pinned identity fact] {content}"
    elif is_opinion:
        text = f"[OPINION/BELIEF] {content}"
    elif importance >= 0.8:
        text = f"[IMPORTANT] {content}"

    req = IngestTurnRequest(
        user_id=user_id,
        session_id=session_id or "_direct",
        role="user",
        content=text,
        source_type=source_type or "conversation",
        source_mcp_tool=source_mcp_tool,
    )
    response = await ctx.ingestion_service.enqueue_turn(req)
    return f"Memory queued for extraction and storage. job_id={response.id}"


@mcp.tool()
async def memory_context(
    user_id: str,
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
    lines: list[str] = ["## Memory Context"]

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

    recent = [m for m in all_by_importance if not m.pinned and m.importance >= 0.5][:10]
    if recent:
        lines.append("\n### Recent High-Importance Facts")
        for m in recent:
            lines.append(f"- {m.content}")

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
    uid = UUID(memory_id)
    memory = await ctx.postgres.get_memory(uid)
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
        history = await ctx.postgres.get_memory_history(uid)
        if len(history) > 1:
            lines.append(f"\nHistory ({len(history)} versions):")
            for h in history:
                valid_end = h.t_valid_end.date() if h.t_valid_end else "present"
                lines.append(f"  [{h.t_valid_start.date()} → {valid_end}] {h.content}")

    return "\n".join(lines)


@mcp.tool()
async def memory_pin(memory_id: str) -> str:
    """Pin a memory so it is always included in context regardless of recency or query.

    Use for critical identity facts (name, occupation, key preferences) that should always be in context.
    """
    ctx = await _get_ctx()
    uid = UUID(memory_id)
    updated = await ctx.postgres.patch_memory(uid, MemoryPatch(pinned=True))
    if updated is None:
        return f"Memory {memory_id} not found."
    return f"Memory {memory_id} pinned."


@mcp.tool()
async def memory_unpin(memory_id: str) -> str:
    """Remove the pin from a memory, allowing it to be subject to normal temporal decay."""
    ctx = await _get_ctx()
    uid = UUID(memory_id)
    updated = await ctx.postgres.patch_memory(uid, MemoryPatch(pinned=False))
    if updated is None:
        return f"Memory {memory_id} not found."
    return f"Memory {memory_id} unpinned."


@mcp.tool()
async def memory_get_questions(user_id: str, limit: int = 5) -> str:
    """Get clarification questions the memory system needs answered.

    These are ambiguities or gaps the system detected and could not resolve automatically.
    Ask them naturally during conversation when the topic comes up — do not read them as a list.
    After the user answers, call remember_turn with their answer.
    """
    ctx = await _get_ctx()
    questions = await ctx.postgres.get_pending_questions(user_id)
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


@mcp.tool()
async def conversation_search(
    user_id: str,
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

    conditions: list[str] = ["user_id = (SELECT id FROM users WHERE external_id = $1)"]
    params: list[object] = [user_id]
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


@mcp.tool()
async def memory_search_tags(query: str, include_deprecated: bool = False) -> str:
    """Search the tag hierarchy by description.

    Returns matching tag paths and their memory counts.
    Use before memory_retrieve when you are unsure which tags apply.
    """
    ctx = await _get_ctx()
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


@mcp.tool()
async def tag_create(path: str, description: str) -> str:
    """Create a new tag in the hierarchy.

    The parent tag must already exist. Max depth is 5 levels.
    Do not create tags under source.* or context.system.* — those subtrees are managed automatically.

    path: full dot-notation path, e.g. person.preferences.music.
    """
    ctx = await _get_ctx()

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


@mcp.tool()
async def tag_merge(source_path: str, target_path: str) -> str:
    """Merge one tag into another.

    All memories tagged with source_path are re-tagged with target_path.
    source_path is then deprecated.
    Cannot merge source.* or context.system.* tags.
    """
    ctx = await _get_ctx()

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


@mcp.tool()
async def tag_rename(path: str, description: str) -> str:
    """Update a tag's description.

    Does not change the path — use tag_merge to consolidate tags.
    """
    ctx = await _get_ctx()
    updated = await ctx.postgres.update_tag(path=path, description=description)
    if updated is None:
        return f"Tag '{path}' not found."
    return f"Tag '{path}' description updated."


# ─────────────────────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="stdio")
