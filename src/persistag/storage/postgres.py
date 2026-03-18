"""
PostgreSQL storage layer.

Handles: memory records, episodic log, tag nodes, tag closure table,
ingestion job queue (SKIP LOCKED), advisory locks, IDF table,
user records, and clarification questions.
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from collections.abc import Callable
from datetime import datetime
from typing import Any, AsyncIterator, Optional
from uuid import UUID

import asyncpg  # type: ignore[import-untyped]
import mmh3

from persistag.config import PostgresSettings
from persistag.models import (
    ApiKeyRecord,
    ApiKeyScope,
    ClarificationQuestion,
    EpisodicEntry,
    IngestionJob,
    MemoryFilterStatus,
    MemoryPatch,
    MemoryRecord,
    MemorySortOrder,
    QuestionStatus,
    TagNode,
    TagTree,
    User,
    QuestionPriority,
)

logger = logging.getLogger(__name__)


class PostgresStore:
    def __init__(self, settings: PostgresSettings):
        self.settings = settings
        self._pool: Optional[asyncpg.Pool] = None

    async def connect(self) -> None:
        self._pool = await asyncpg.create_pool(
            dsn=self.settings.dsn,
            min_size=2,
            max_size=self.settings.pool_size,
            command_timeout=30,
        )
        logger.info("Postgres pool connected")

    async def close(self) -> None:
        if self._pool:
            await self._pool.close()

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[asyncpg.pool.PoolConnectionProxy]:
        if self._pool is None:
            raise RuntimeError("PostgresStore not connected")
        async with self._pool.acquire() as conn:
            yield conn

    async def execute(self, sql: str, *args: Any) -> str:
        async with self.acquire() as conn:
            return await conn.execute(sql, *args)

    # ─────────────────────────────────────────────────────────────
    # Users
    # ─────────────────────────────────────────────────────────────

    async def upsert_user(self, external_id: str) -> User:
        """Create user if not exists, return the current record."""
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO users (external_id)
                VALUES ($1)
                ON CONFLICT (external_id) DO UPDATE SET updated_at = NOW()
                RETURNING *
                """,
                external_id,
            )
        if row is None:
            raise RuntimeError(f"upsert_user returned no row for external_id={external_id!r}")
        return User(**{k: v for k, v in row.items()})

    async def get_user(self, external_id: str) -> Optional[User]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM users WHERE external_id=$1", external_id
            )
        return User(**{k: v for k, v in row.items()}) if row else None

    async def increment_user_stats(
        self,
        external_id: str,
        turns: int = 0,
        bytes_ingested: int = 0,
        memories: int = 0,
    ) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """
                UPDATE users SET
                    total_turns_ingested  = total_turns_ingested  + $2,
                    total_bytes_ingested  = total_bytes_ingested  + $3,
                    total_memories_stored = total_memories_stored + $4,
                    updated_at = NOW()
                WHERE external_id = $1
                """,
                external_id, turns, bytes_ingested, memories,
            )

    async def update_user_settings(
        self,
        external_id: str,
        max_active_questions: Optional[int] = None,
        question_stale_days: Optional[int] = None,
        max_question_length: Optional[int] = None,
    ) -> Optional[User]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE users SET
                    max_active_questions = COALESCE($2, max_active_questions),
                    question_stale_days  = COALESCE($3, question_stale_days),
                    max_question_length  = COALESCE($4, max_question_length),
                    updated_at = NOW()
                WHERE external_id = $1
                RETURNING *
                """,
                external_id, max_active_questions, question_stale_days, max_question_length,
            )
        return User(**{k: v for k, v in row.items()}) if row else None

    # ─────────────────────────────────────────────────────────────
    # Episodic log
    # ─────────────────────────────────────────────────────────────

    async def get_next_turn_index(self, user_id: str, session_id: str) -> int:
        """Return MAX(turn_index) + 1 for the given (user_id, session_id), or 0."""
        async with self.acquire() as conn:
            val = await conn.fetchval(
                "SELECT COALESCE(MAX(turn_index) + 1, 0) FROM episodic_log "
                "WHERE user_id=$1 AND session_id=$2",
                user_id, session_id,
            )
        return int(val)

    async def log_episodic_turn(self, entry: EpisodicEntry) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO episodic_log
                    (id, user_id, session_id, turn_index, role, content,
                     timestamp, entropy_score, importance_flag, processed,
                     content_hash, storage_bytes)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)
                ON CONFLICT (user_id, session_id, turn_index) DO NOTHING
                """,
                entry.id, entry.user_id, entry.session_id, entry.turn_index,
                entry.role, entry.content, entry.timestamp,
                entry.entropy_score, entry.importance_flag, entry.processed,
                entry.content_hash, entry.storage_bytes,
            )

    async def get_recent_turns(
        self,
        user_id: str,
        session_id: str,
        before_index: int,
        limit: int = 3,
    ) -> list[dict[str, str]]:
        """Return the N turns immediately before before_index in session order."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT role, content FROM episodic_log
                WHERE user_id=$1 AND session_id=$2 AND turn_index < $3
                ORDER BY turn_index DESC
                LIMIT $4
                """,
                user_id, session_id, before_index, limit,
            )
        # Return in chronological order (oldest first)
        return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]

    async def is_turn_processed(self, user_id: str, session_id: str, turn_index: int) -> bool:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT processed FROM episodic_log "
                "WHERE user_id=$1 AND session_id=$2 AND turn_index=$3",
                user_id, session_id, turn_index,
            )
            return row["processed"] if row else False

    async def mark_turn_processed(self, user_id: str, session_id: str, turn_index: int) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE episodic_log SET processed=TRUE "
                "WHERE user_id=$1 AND session_id=$2 AND turn_index=$3",
                user_id, session_id, turn_index,
            )

    # ─────────────────────────────────────────────────────────────
    # Memory records
    # ─────────────────────────────────────────────────────────────

    async def upsert_memory(self, memory: MemoryRecord) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO memory_records (
                    id, user_id, session_id, episodic_log_id,
                    memory_type, content, summary, keywords,
                    tags, tag_confidence,
                    epistemological_status, memory_category, scope,
                    source_type, source_mcp_tool, source_document_id,
                    t_valid_start, t_valid_end, t_system_created, t_system_invalidated,
                    importance, pinned, access_count, last_accessed,
                    source_text, source_memory_ids, superseded_by,
                    contradicts, contradiction_checked, contradiction_strategy,
                    qdrant_id, qdrant_synced
                ) VALUES (
                    $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,
                    $17,$18,$19,$20,$21,$22,$23,$24,$25,$26,$27,$28,$29,$30,$31,$32
                )
                ON CONFLICT (id) DO UPDATE SET
                    content = EXCLUDED.content,
                    summary = EXCLUDED.summary,
                    keywords = EXCLUDED.keywords,
                    tags = EXCLUDED.tags,
                    tag_confidence = EXCLUDED.tag_confidence,
                    epistemological_status = EXCLUDED.epistemological_status,
                    memory_category = EXCLUDED.memory_category,
                    scope = EXCLUDED.scope,
                    source_type = EXCLUDED.source_type,
                    source_mcp_tool = EXCLUDED.source_mcp_tool,
                    source_document_id = EXCLUDED.source_document_id,
                    t_valid_end = EXCLUDED.t_valid_end,
                    t_system_invalidated = EXCLUDED.t_system_invalidated,
                    importance = EXCLUDED.importance,
                    pinned = EXCLUDED.pinned,
                    superseded_by = EXCLUDED.superseded_by,
                    contradicts = EXCLUDED.contradicts,
                    contradiction_checked = EXCLUDED.contradiction_checked,
                    qdrant_synced = EXCLUDED.qdrant_synced,
                    updated_at = NOW()
                """,
                memory.id, memory.user_id, memory.session_id, memory.episodic_log_id,
                memory.memory_type.value, memory.content, memory.summary,
                memory.keywords,
                memory.tags, json.dumps(memory.tag_confidence),
                memory.epistemological_status.value, memory.memory_category.value,
                memory.scope.value, memory.source_type.value,
                memory.source_mcp_tool, memory.source_document_id,
                memory.t_valid_start, memory.t_valid_end,
                memory.t_system_created, memory.t_system_invalidated,
                memory.importance, memory.pinned, memory.access_count,
                memory.last_accessed,
                memory.source_text,
                [str(x) for x in memory.source_memory_ids],
                str(memory.superseded_by) if memory.superseded_by else None,
                [str(x) for x in memory.contradicts],
                memory.contradiction_checked, memory.contradiction_strategy.value,
                memory.qdrant_id, memory.qdrant_synced,
            )
            
            logger.debug(
                "Upserted memory [id=%s user_id=%s tags=%s importance=%s]",
                memory.id, memory.user_id, memory.tags, memory.importance,
            )

    async def get_memory(self, memory_id: UUID, user_id: Optional[str] = None) -> Optional[MemoryRecord]:
        async with self.acquire() as conn:
            if user_id is not None:
                row = await conn.fetchrow(
                    "SELECT * FROM memory_records WHERE id=$1 AND user_id=$2", memory_id, user_id
                )
            else:
                row = await conn.fetchrow(
                    "SELECT * FROM memory_records WHERE id=$1", memory_id
                )
            return _row_to_memory(row) if row else None

    async def get_memory_history(self, memory_id: UUID, user_id: Optional[str] = None) -> list[MemoryRecord]:
        """Follow the superseded_by chain to return full temporal history."""
        memories: list[MemoryRecord] = []
        current_id: UUID | None = memory_id
        seen: set[UUID] = set()
        async with self.acquire() as conn:
            while current_id and current_id not in seen:
                seen.add(current_id)
                if user_id is not None:
                    row = await conn.fetchrow(
                        "SELECT * FROM memory_records WHERE id=$1 AND user_id=$2", current_id, user_id
                    )
                else:
                    row = await conn.fetchrow(
                        "SELECT * FROM memory_records WHERE id=$1", current_id
                    )
                if not row:
                    break
                memories.append(_row_to_memory(row))
                superseded_rows = await conn.fetch(
                    "SELECT id FROM memory_records WHERE superseded_by=$1", current_id
                )
                current_id = superseded_rows[0]["id"] if superseded_rows else None
        return memories

    async def list_memories(
        self,
        user_id: str,
        status: MemoryFilterStatus = MemoryFilterStatus.VALID,
        memory_types: Optional[list[str]] = None,
        tags: Optional[list[str]] = None,
        q: Optional[str] = None,
        sort: MemorySortOrder = MemorySortOrder.RECENT,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[MemoryRecord], int]:
        conditions = ["user_id=$1"]
        params: list[Any] = [user_id]
        p = 2

        if status == MemoryFilterStatus.VALID:
            conditions.append("is_valid=TRUE")
        elif status == MemoryFilterStatus.INVALID:
            conditions.append("is_valid=FALSE")

        if memory_types:
            conditions.append(f"memory_type = ANY(${p})")
            params.append(memory_types)
            p += 1

        if tags:
            conditions.append(f"tags && ${p}")
            params.append(tags)
            p += 1

        if q:
            conditions.append(f"content ILIKE ${p}")
            params.append(f"%{q}%")
            p += 1

        where = " AND ".join(conditions)
        order = {
            MemorySortOrder.RECENT: "last_accessed DESC",
            MemorySortOrder.IMPORTANCE: "importance DESC",
            MemorySortOrder.CREATED: "created_at DESC",
        }.get(sort, "last_accessed DESC")

        offset = (page - 1) * page_size

        async with self.acquire() as conn:
            total = (await conn.fetchval(
                f"SELECT COUNT(*) FROM memory_records WHERE {where}", *params
            )) or 0
            rows = await conn.fetch(
                f"SELECT * FROM memory_records WHERE {where} "
                f"ORDER BY pinned DESC, {order} "
                f"LIMIT ${p} OFFSET ${p+1}",
                *params, page_size, offset,
            )
        return [_row_to_memory(r) for r in rows], total

    async def patch_memory(self, memory_id: UUID, patch: MemoryPatch, user_id: Optional[str] = None) -> Optional[MemoryRecord]:
        sets: list[str] = []
        params: list[Any] = []
        p = 1

        if patch.content is not None:
            sets.append(f"content=${p}")
            params.append(patch.content)
            p += 1
        if patch.tags is not None:
            sets.append(f"tags=${p}")
            params.append(patch.tags)
            p += 1
            sets.append("qdrant_synced=FALSE")  # Needs re-embedding
        if patch.importance is not None:
            sets.append(f"importance=${p}")
            params.append(patch.importance)
            p += 1
        if patch.pinned is not None:
            sets.append(f"pinned=${p}")
            params.append(patch.pinned)
            p += 1
        if patch.summary is not None:
            sets.append(f"summary=${p}")
            params.append(patch.summary)
            p += 1

        if not sets:
            return await self.get_memory(memory_id, user_id=user_id)

        sets.append("updated_at=NOW()")
        if patch.content is not None:
            sets.append("qdrant_synced=FALSE")  # Re-embed needed

        params.append(memory_id)
        where = f"id=${p}"
        if user_id is not None:
            p += 1
            params.append(user_id)
            where += f" AND user_id=${p}"
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                f"UPDATE memory_records SET {', '.join(sets)} "
                f"WHERE {where} RETURNING *",
                *params,
            )
        return _row_to_memory(row) if row else None

    async def invalidate_memory(self, memory_id: UUID, user_id: Optional[str] = None) -> bool:
        async with self.acquire() as conn:
            if user_id is not None:
                result = await conn.execute(
                    "UPDATE memory_records SET t_valid_end=NOW(), updated_at=NOW() "
                    "WHERE id=$1 AND user_id=$2 AND is_valid=TRUE",
                    memory_id, user_id,
                )
            else:
                result = await conn.execute(
                    "UPDATE memory_records SET t_valid_end=NOW(), updated_at=NOW() "
                    "WHERE id=$1 AND is_valid=TRUE",
                    memory_id,
                )
        return result == "UPDATE 1"

    async def increment_access(self, memory_id: UUID) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE memory_records SET access_count=access_count+1, "
                "last_accessed=NOW() WHERE id=$1",
                memory_id,
            )

    async def get_unsynced_memories(self, limit: int = 100) -> list[MemoryRecord]:
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM memory_records WHERE qdrant_synced=FALSE "
                "ORDER BY created_at ASC LIMIT $1",
                limit,
            )
        return [_row_to_memory(r) for r in rows]

    async def mark_qdrant_synced(self, memory_id: UUID) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE memory_records SET qdrant_synced=TRUE WHERE id=$1", memory_id
            )

    async def get_distinct_user_ids(self) -> list[str]:
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT DISTINCT user_id FROM memory_records"
            )
        return [r["user_id"] for r in rows]

    async def get_user_stats(self, user_id: str) -> dict[str, Any]:
        async with self.acquire() as conn:
            total = await conn.fetchval(
                "SELECT COUNT(*) FROM memory_records WHERE user_id=$1", user_id
            )
            valid = await conn.fetchval(
                "SELECT COUNT(*) FROM memory_records WHERE user_id=$1 AND is_valid=TRUE", user_id
            )
            pinned = await conn.fetchval(
                "SELECT COUNT(*) FROM memory_records WHERE user_id=$1 AND pinned=TRUE", user_id
            )
            by_type = await conn.fetch(
                "SELECT memory_type, COUNT(*) as cnt FROM memory_records "
                "WHERE user_id=$1 GROUP BY memory_type",
                user_id,
            )
            top_tags = await conn.fetch(
                """
                SELECT unnest(tags) as tag, COUNT(*) as cnt
                FROM memory_records WHERE user_id=$1 AND is_valid=TRUE
                GROUP BY tag ORDER BY cnt DESC LIMIT 10
                """,
                user_id,
            )
            unsynced = await conn.fetchval(
                "SELECT COUNT(*) FROM memory_records WHERE user_id=$1 AND qdrant_synced=FALSE",
                user_id,
            )
            oldest = await conn.fetchval(
                "SELECT MIN(created_at) FROM memory_records WHERE user_id=$1", user_id
            )
            newest = await conn.fetchval(
                "SELECT MAX(created_at) FROM memory_records WHERE user_id=$1", user_id
            )
            user_row = await conn.fetchrow(
                "SELECT total_turns_ingested, total_bytes_ingested FROM users WHERE external_id=$1",
                user_id,
            )
        return {
            "total_memories": total,
            "valid_memories": valid,
            "invalid_memories": (total or 0) - (valid or 0),
            "pinned_memories": pinned,
            "by_type": {r["memory_type"]: r["cnt"] for r in by_type},
            "top_tags": [{"path": r["tag"], "count": r["cnt"]} for r in top_tags],
            "qdrant_unsynced": unsynced,
            "queue_depth": await self.job_queue_depth(),
            "oldest_memory": oldest,
            "newest_memory": newest,
            "total_turns_ingested": user_row["total_turns_ingested"] if user_row else 0,
            "total_bytes_ingested": user_row["total_bytes_ingested"] if user_row else 0,
        }

    async def delete_user_data(self, user_id: str) -> dict[str, Any]:
        async with self.acquire() as conn:
            memories = await conn.fetchval(
                "WITH d AS (DELETE FROM memory_records WHERE user_id=$1 RETURNING id) SELECT COUNT(*) FROM d",
                user_id,
            )
            episodes = await conn.fetchval(
                "WITH d AS (DELETE FROM episodic_log WHERE user_id=$1 RETURNING id) SELECT COUNT(*) FROM d",
                user_id,
            )
            jobs = await conn.fetchval(
                "WITH d AS (DELETE FROM ingestion_jobs WHERE user_id=$1 RETURNING id) SELECT COUNT(*) FROM d",
                user_id,
            )
        return {"memories": memories, "episodic_entries": episodes, "jobs": jobs}

    # ─────────────────────────────────────────────────────────────
    # Tag tree
    # ─────────────────────────────────────────────────────────────

    async def load_full_tag_tree(self) -> TagTree:
        async with self.acquire() as conn:
            rows = await conn.fetch("SELECT * FROM tag_nodes ORDER BY depth ASC, path ASC")
        nodes = {r["path"]: TagNode(**dict(r)) for r in rows}
        roots = [p for p, n in nodes.items() if not n.parent_path]
        return TagTree(nodes=nodes, roots=roots)

    async def get_tag_subtree_paths(self, path: str) -> list[str]:
        """Return path and all descendant paths using the closure table."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT descendant_path FROM tag_closure WHERE ancestor_path=$1",
                path,
            )
        return [r["descendant_path"] for r in rows]

    async def get_tag_node(self, path: str) -> Optional[dict[str, Any]]:
        async with self.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM tag_nodes WHERE path=$1", path)
        return {k: v for k, v in row.items()} if row else None

    async def create_tag(self, path: str, description: str = "", parent_path: Optional[str] = None) -> dict[str, Any]:
        label = path.split(".")[-1]
        depth = path.count(".")
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO tag_nodes (path, label, parent_path, description, depth)
                VALUES ($1,$2,$3,$4,$5)
                ON CONFLICT (path) DO UPDATE SET description=EXCLUDED.description
                RETURNING *
                """,
                path, label, parent_path or (path.rsplit(".", 1)[0] if "." in path else None),
                description, depth,
            )
        if row is None:
            raise RuntimeError(f"INSERT INTO tag_nodes returned no row for path={path!r}")
        return {k: v for k, v in row.items()}

    async def update_tag(self, path: str, description: Optional[str] = None) -> Optional[dict[str, Any]]:
        if description is None:
            return await self.get_tag_node(path)
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "UPDATE tag_nodes SET description=$1, updated_at=NOW() "
                "WHERE path=$2 RETURNING *",
                description, path,
            )
        return {k: v for k, v in row.items()} if row else None

    async def merge_tag(self, source_path: str, target_path: str) -> int:
        """Deprecate source_path, reassign all its memories to target_path."""
        async with self.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE memory_records
                SET tags = array_replace(tags, $1, $2), updated_at=NOW(), qdrant_synced=FALSE
                WHERE $1 = ANY(tags)
                """,
                source_path, target_path,
            )
            count = int(result.split()[-1])
            await conn.execute(
                "UPDATE tag_nodes SET is_deprecated=TRUE, deprecated_replaced_by=$1, "
                "updated_at=NOW() WHERE path=$2",
                target_path, source_path,
            )
            await self._update_tag_memory_counts(conn)
        return count

    async def get_tag_children(self, path: str) -> list[str]:
        """Return direct child paths of a tag node."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT path FROM tag_nodes WHERE parent_path=$1 AND is_deprecated=FALSE",
                path,
            )
        return [r["path"] for r in rows]

    async def reparent_tag(self, path: str, new_parent: Optional[str]) -> None:
        """Update a tag node's parent_path and recompute its depth."""
        new_depth = (new_parent.count(".") + 1) if new_parent else 0
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE tag_nodes SET parent_path=$1, depth=$2, updated_at=NOW() WHERE path=$3",
                new_parent, new_depth, path,
            )

    async def get_memories_by_tag(self, tag_path: str, user_id: str) -> list[MemoryRecord]:
        """Return all valid memories carrying the given tag for the given user."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM memory_records WHERE user_id=$1 AND $2=ANY(tags) AND is_valid=TRUE",
                user_id, tag_path,
            )
        return [_row_to_memory(r) for r in rows]

    async def get_all_user_ids_with_tag(self, tag_path: str) -> list[str]:
        """Return distinct user IDs that have at least one memory carrying the given tag."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT DISTINCT user_id FROM memory_records WHERE $1=ANY(tags) AND is_valid=TRUE",
                tag_path,
            )
        return [r["user_id"] for r in rows]

    async def _update_tag_memory_counts(self, conn: asyncpg.pool.PoolConnectionProxy) -> None:
        await conn.execute(
            """
            UPDATE tag_nodes tn
            SET memory_count = (
                SELECT COUNT(DISTINCT m.id)
                FROM memory_records m
                WHERE tn.path = ANY(m.tags) AND m.is_valid = TRUE
            )
            """
        )

    async def seed_initial_tags(self) -> None:
        """Insert the seed tag vocabulary if the table is empty."""
        async with self.acquire() as conn:
            count = await conn.fetchval("SELECT COUNT(*) FROM tag_nodes")
            if (count or 0) > 0:
                return

        seed = [
            # User information
            ("user", None, "Information about the user"),
            ("user.identity", "user", "Name, age, location, occupation"),
            ("user.preferences", "user", "Likes, dislikes, tastes"),
            ("user.preferences.food", "user.preferences", "Food and dining preferences"),
            ("user.preferences.entertainment", "user.preferences", "Entertainment and media"),
            ("user.preferences.work-style", "user.preferences", "Work habits and preferences"),
            ("user.relationships", "user", "Family, friends, colleagues"),
            ("user.health", "user", "Health conditions and habits"),
            ("user.beliefs", "user", "Values, opinions, worldview"),
            # Context
            ("context", None, "Contextual information"),
            ("context.location", "context", "Geographic information"),
            ("context.location.current", "context.location", "Current location"),
            ("context.location.history", "context.location", "Past locations"),
            ("context.time", "context", "Temporal context and schedules"),
            ("context.system", "context", "Which AI system/app the user was in"),
            ("context.system.claude-code", "context.system", "Claude Code CLI"),
            ("context.system.claude-desktop", "context.system", "Claude Desktop app"),
            ("context.system.cursor", "context.system", "Cursor IDE"),
            ("context.system.n8n", "context.system", "n8n workflow automation"),
            ("context.system.web", "context.system", "Claude web interface"),
            # Projects (plural — users work on multiple)
            ("projects", None, "Projects and work"),
            ("projects.status", "projects", "Project states and progress"),
            ("projects.goals", "projects", "Objectives and milestones"),
            ("projects.technical", "projects", "Technical decisions and architecture"),
            # Knowledge
            ("knowledge", None, "Facts and information"),
            ("knowledge.fact", "knowledge", "Factual statements"),
            ("knowledge.opinion", "knowledge", "Opinions and assessments"),
            # Events
            ("event", None, "Things that happen"),
            ("event.past", "event", "Past events"),
            ("event.planned", "event", "Upcoming events and plans"),
            # Source (system-managed — protected from consolidation merge/prune)
            ("source", None, "Where this memory came from"),
            ("source.conversation", "source", "From a direct user conversation"),
            ("source.web-search", "source", "From a web search (any search MCP tool)"),
            ("source.notes", "source", "From user-provided notes or documents"),
            ("source.document", "source", "From an uploaded or linked document"),
            ("source.system", "source", "System-generated"),
            ("source.mcp", "source", "From an MCP tool call"),
        ]
        for path, parent, desc in seed:
            await self.create_tag(path, desc, parent)
        logger.info("Seeded initial tag vocabulary [count=%s]", len(seed))

    # ─────────────────────────────────────────────────────────────
    # Clarification questions
    # ─────────────────────────────────────────────────────────────

    async def create_question(self, question: ClarificationQuestion) -> ClarificationQuestion:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO clarification_questions
                    (id, user_id, question, context, source_memory_ids,
                     priority, status, auto_answerable, mcp_tool_hint)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                RETURNING *
                """,
                question.id, question.user_id, question.question, question.context,
                [str(x) for x in question.source_memory_ids],
                question.priority.value, question.status.value,
                question.auto_answerable, question.mcp_tool_hint,
            )
        if row is None:
            raise RuntimeError("create_question returned no row")
        return _row_to_question(row)

    async def get_questions(self, user_id: str, status: Optional[QuestionStatus] = None, priority: Optional[QuestionPriority] = None) -> list[ClarificationQuestion]:
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM clarification_questions "
                "WHERE user_id=$1 AND ($2::text IS NULL OR status=$2::text) AND ($3::text IS NULL OR priority=$3::text) "
                "ORDER BY priority ASC, created_at ASC",
                user_id, status.value if status else None, priority.value if priority else None
            )
        return [_row_to_question(r) for r in rows]

    async def get_pending_questions(self, user_id: str) -> list[ClarificationQuestion]:
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM clarification_questions "
                "WHERE user_id=$1 AND status='pending' "
                "ORDER BY priority ASC, created_at ASC",
                user_id,
            )
        return [_row_to_question(r) for r in rows]

    async def count_pending_questions(self, user_id: str) -> int:
        async with self.acquire() as conn:
            val = await conn.fetchval(
                "SELECT COUNT(*) FROM clarification_questions WHERE user_id=$1 AND status='pending'",
                user_id,
            )
        return int(val or 0)

    async def answer_question(self, question_id: UUID, answer: str) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE clarification_questions SET status='answered', "
                "answer=$1, answered_at=NOW(), updated_at=NOW() WHERE id=$2",
                answer, question_id,
            )

    async def dismiss_question(self, question_id: UUID) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE clarification_questions SET status='dismissed', "
                "updated_at=NOW() WHERE id=$2 AND priority != 'critical'",
                question_id,
            )

    async def mark_question_presented(self, question_id: UUID) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE clarification_questions SET presented_to_user=TRUE, "
                "presented_at=NOW(), updated_at=NOW() WHERE id=$1",
                question_id,
            )

    async def get_question(self, question_id: UUID) -> Optional[ClarificationQuestion]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM clarification_questions WHERE id=$1", question_id
            )
        return _row_to_question(row) if row else None

    async def update_question_status(
        self,
        question_id: UUID,
        status: QuestionStatus,
        answer: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Optional[ClarificationQuestion]:
        async with self.acquire() as conn:
            if user_id is not None:
                row = await conn.fetchrow(
                    """
                    UPDATE clarification_questions SET
                        status = $2,
                        answer = COALESCE($3, answer),
                        answered_at = CASE WHEN $2 IN ('answered', 'auto_answered') THEN NOW() ELSE answered_at END,
                        updated_at = NOW()
                    WHERE id = $1 AND user_id = $4
                    RETURNING *
                    """,
                    question_id, status.value, answer, user_id,
                )
            else:
                row = await conn.fetchrow(
                    """
                    UPDATE clarification_questions SET
                        status = $2,
                        answer = COALESCE($3, answer),
                        answered_at = CASE WHEN $2 IN ('answered', 'auto_answered') THEN NOW() ELSE answered_at END,
                        updated_at = NOW()
                    WHERE id = $1
                    RETURNING *
                    """,
                    question_id, status.value, answer,
                )
        return _row_to_question(row) if row else None

    async def get_auto_answerable_questions(self, user_id: str) -> list[ClarificationQuestion]:
        """Return pending auto-answerable questions that haven't been attempted yet."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM clarification_questions
                WHERE user_id=$1
                  AND status='pending'
                  AND auto_answerable=TRUE
                  AND auto_answer_attempted=FALSE
                ORDER BY priority ASC, created_at ASC
                """,
                user_id,
            )
        return [_row_to_question(r) for r in rows]

    async def mark_auto_answer_attempted(self, question_id: UUID) -> None:
        """Record that an auto-answer attempt has been made (regardless of outcome)."""
        async with self.acquire() as conn:
            await conn.execute(
                """
                UPDATE clarification_questions
                SET auto_answer_attempted=TRUE, auto_answer_attempted_at=NOW(), updated_at=NOW()
                WHERE id=$1
                """,
                question_id,
            )

    async def list_sessions(
        self,
        user_id: str,
        page: int = 1,
        page_size: int = 20,
    ) -> tuple[list[dict[str, object]], int]:
        offset = (page - 1) * page_size
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT session_id,
                       MIN(timestamp) AS started_at,
                       MAX(timestamp) AS last_turn_at,
                       COUNT(*) AS turn_count
                FROM episodic_log
                WHERE user_id = (SELECT id FROM users WHERE external_id = $1)
                GROUP BY session_id
                ORDER BY last_turn_at DESC
                LIMIT $2 OFFSET $3
                """,
                user_id, page_size, offset,
            )
            total_val = await conn.fetchval(
                """
                SELECT COUNT(DISTINCT session_id)
                FROM episodic_log
                WHERE user_id = (SELECT id FROM users WHERE external_id = $1)
                """,
                user_id,
            )
        sessions = [
            {
                "session_id": r["session_id"],
                "started_at": r["started_at"],
                "last_turn_at": r["last_turn_at"],
                "turn_count": r["turn_count"],
            }
            for r in rows
        ]
        return sessions, int(total_val or 0)

    async def search_conversations(
        self,
        user_id: str,
        query: str,
        session_id: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        top_k: int = 10,
    ) -> list[dict[str, object]]:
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

        async with self.acquire() as conn:
            rows = await conn.fetch(sql, *params)

        return [dict(r) for r in rows]

    # ─────────────────────────────────────────────────────────────
    # Job queue (SKIP LOCKED)
    # ─────────────────────────────────────────────────────────────

    async def enqueue_job(self, job: IngestionJob) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO ingestion_jobs
                    (id, user_id, session_id, priority, status, payload,
                     turns_submitted, retry_count)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8)
                """,
                job.id, job.user_id, job.session_id, job.priority,
                job.status, json.dumps(job.payload), job.turns_submitted,
                job.retry_count,
            )

    async def claim_next_job(self) -> Optional[IngestionJob]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE ingestion_jobs
                SET status='processing', started_at=NOW()
                WHERE id = (
                    SELECT id FROM ingestion_jobs
                    WHERE status='queued'
                      AND (next_retry_at IS NULL OR next_retry_at <= NOW())
                    ORDER BY priority ASC, created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING *
                """
            )
        return _row_to_job(row) if row else None

    async def complete_job(self, job_id: UUID, facts_extracted: int) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE ingestion_jobs SET status='done', completed_at=NOW(), "
                "facts_extracted=$1 WHERE id=$2",
                facts_extracted, job_id,
            )

    async def fail_job(self, job_id: UUID, error: str, requeue_delay_seconds: Optional[int] = None) -> None:
        async with self.acquire() as conn:
            if requeue_delay_seconds is not None:
                await conn.execute(
                    "UPDATE ingestion_jobs SET status='queued', "
                    "retry_count=retry_count+1, error_message=$1, "
                    "next_retry_at=NOW() + ($2 * INTERVAL '1 second') "
                    "WHERE id=$3",
                    error, requeue_delay_seconds, job_id,
                )
            else:
                await conn.execute(
                    "UPDATE ingestion_jobs SET status='failed', completed_at=NOW(), "
                    "error_message=$1 WHERE id=$2",
                    error, job_id,
                )

    async def get_job(self, job_id: UUID, user_id: Optional[str] = None) -> Optional[IngestionJob]:
        async with self.acquire() as conn:
            if user_id is not None:
                row = await conn.fetchrow(
                    "SELECT * FROM ingestion_jobs WHERE id=$1 AND user_id=$2", job_id, user_id
                )
            else:
                row = await conn.fetchrow("SELECT * FROM ingestion_jobs WHERE id=$1", job_id)
        return _row_to_job(row) if row else None

    async def job_queue_depth(self) -> int:
        async with self.acquire() as conn:
            return await conn.fetchval(
                "SELECT COUNT(*) FROM ingestion_jobs WHERE status='queued'"
            ) or 0

    # ─────────────────────────────────────────────────────────────
    # Advisory locks (dedup)
    # ─────────────────────────────────────────────────────────────

    @asynccontextmanager
    async def advisory_lock(self, key: str) -> AsyncIterator[bool]:
        """
        Attempt to acquire a Postgres advisory lock for the duration of the block.
        Yields True if acquired, False if already held by another worker.
        Lock is automatically released when the context exits.
        """
        lock_key = mmh3.hash64(key)[0]
        async with self.acquire() as conn:
            acquired = await conn.fetchval(
                "SELECT pg_try_advisory_lock($1)", lock_key
            )
            try:
                yield bool(acquired)
            finally:
                if acquired:
                    await conn.execute("SELECT pg_advisory_unlock($1)", lock_key)

    # ─────────────────────────────────────────────────────────────
    # LISTEN / NOTIFY (tag cache invalidation)
    # ─────────────────────────────────────────────────────────────

    async def listen_for_notifications(
        self,
        channel: str,
        callback: Callable[[], None],
    ) -> None:
        """
        Background coroutine: listen on a Postgres NOTIFY channel.
        Calls callback() whenever a notification arrives.
        Reconnects automatically on failure.
        """
        while True:
            try:
                conn = await asyncpg.connect(dsn=self.settings.dsn)
                def _listener(*_: object) -> None:
                    callback()
                await conn.add_listener(channel, _listener)
                logger.debug("Listening for Postgres notifications [channel=%s]", channel)
                while True:
                    await asyncio.sleep(30)
                    await conn.execute("SELECT 1")  # keepalive
            except asyncio.CancelledError:
                return
            except Exception as e:
                logger.warning("Notification listener error, reconnecting [error=%s]", e)
                await asyncio.sleep(5)

    # ─────────────────────────────────────────────────────────────
    # BM25 IDF table
    # ─────────────────────────────────────────────────────────────

    async def load_idf_table(self) -> dict[int, float]:
        async with self.acquire() as conn:
            rows = await conn.fetch("SELECT token_hash, idf_score FROM bm25_idf")
        return {r["token_hash"]: r["idf_score"] for r in rows}

    async def update_idf_table(self, idf_data: list[tuple[int, str, int, float]]) -> None:
        """Bulk upsert: list of (token_hash, token, doc_frequency, idf_score)."""
        async with self.acquire() as conn:
            await conn.executemany(
                """
                INSERT INTO bm25_idf (token_hash, token, doc_frequency, idf_score, updated_at)
                VALUES ($1,$2,$3,$4,NOW())
                ON CONFLICT (token_hash) DO UPDATE SET
                    doc_frequency=EXCLUDED.doc_frequency,
                    idf_score=EXCLUDED.idf_score,
                    updated_at=NOW()
                """,
                idf_data,
            )

    # ─────────────────────────────────────────────────────────────
    # Consolidation runs
    # ─────────────────────────────────────────────────────────────

    async def start_consolidation_run(self, triggered_by: str = "manual") -> UUID:
        from uuid import uuid4
        run_id = uuid4()
        async with self.acquire() as conn:
            await conn.execute(
                "INSERT INTO consolidation_runs (id, triggered_by, status) VALUES ($1,$2,'running')",
                run_id, triggered_by,
            )
        return run_id

    async def finish_consolidation_run(self, run_id: UUID, result: dict[str, Any]) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                """
                UPDATE consolidation_runs SET
                    status='done', completed_at=NOW(),
                    tags_merged=$1, tags_split=$2, tags_deprecated=$3,
                    reflections_created=$4
                WHERE id=$5
                """,
                result.get("tags_merged", 0), result.get("tags_split", 0),
                result.get("tags_deprecated", 0), result.get("reflections_created", 0),
                run_id,
            )

    async def fail_consolidation_run(self, run_id: UUID, error: str) -> None:
        async with self.acquire() as conn:
            await conn.execute(
                "UPDATE consolidation_runs SET status='failed', completed_at=NOW(), "
                "error_message=$1 WHERE id=$2",
                error, run_id,
            )

    async def get_last_consolidation_run(self) -> Optional[dict[str, Any]]:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM consolidation_runs ORDER BY started_at DESC LIMIT 1"
            )
        return {k: v for k, v in row.items()} if row else None

    async def sample_memories_by_tag(self, tag_path: str, limit: int = 8) -> list[MemoryRecord]:
        """Return a sample of valid memories that carry the given tag (across all users)."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM memory_records "
                "WHERE $1 = ANY(tags) AND is_valid=TRUE "
                "ORDER BY importance DESC LIMIT $2",
                tag_path, limit,
            )
        return [_row_to_memory(r) for r in rows]

    async def prune_deprecated_tags(self) -> int:
        """
        Delete deprecated leaf tag nodes that have 0 memories and no active children.
        Protected subtrees (source.*, context.system.*) are never pruned.
        Returns the number of tags removed.
        """
        async with self.acquire() as conn:
            # Remove closure rows first to satisfy the FK constraint before
            # deleting the tag_nodes rows themselves.
            await conn.execute(
                """
                DELETE FROM tag_closure
                WHERE ancestor_path IN (
                    SELECT path FROM tag_nodes
                    WHERE is_deprecated = TRUE
                      AND memory_count = 0
                      AND path NOT LIKE 'source%'
                      AND path NOT LIKE 'context.system%'
                      AND path NOT IN (
                          SELECT DISTINCT parent_path FROM tag_nodes
                          WHERE parent_path IS NOT NULL AND is_deprecated = FALSE
                      )
                )
                OR descendant_path IN (
                    SELECT path FROM tag_nodes
                    WHERE is_deprecated = TRUE
                      AND memory_count = 0
                      AND path NOT LIKE 'source%'
                      AND path NOT LIKE 'context.system%'
                      AND path NOT IN (
                          SELECT DISTINCT parent_path FROM tag_nodes
                          WHERE parent_path IS NOT NULL AND is_deprecated = FALSE
                      )
                )
                """
            )
            result = await conn.execute(
                """
                DELETE FROM tag_nodes
                WHERE is_deprecated = TRUE
                  AND memory_count = 0
                  AND path NOT LIKE 'source%'
                  AND path NOT LIKE 'context.system%'
                  AND path NOT IN (
                      SELECT DISTINCT parent_path FROM tag_nodes
                      WHERE parent_path IS NOT NULL AND is_deprecated = FALSE
                  )
                """
            )
        removed = int(result.split()[-1])
        logger.info("Pruned deprecated empty tags [count=%d]", removed)
        return removed

    async def get_frequently_accessed_memories(
        self,
        user_id: str,
        min_access_count: int = 10,
        limit: int = 100,
    ) -> list[MemoryRecord]:
        """Return valid memories accessed at least ``min_access_count`` times."""
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM memory_records
                WHERE user_id = $1
                  AND is_valid = TRUE
                  AND access_count >= $2
                ORDER BY access_count DESC
                LIMIT $3
                """,
                user_id, min_access_count, limit,
            )
        return [_row_to_memory(r) for r in rows]

    async def expire_stale_session_memories(
        self,
        user_id: str,
        older_than_hours: int = 24,
    ) -> int:
        """
        Soft-expire SESSION-scoped memories older than ``older_than_hours`` hours
        by setting t_valid_end = NOW().  Returns the number of memories expired.
        """
        async with self.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE memory_records
                SET t_valid_end = NOW(), is_valid = FALSE,
                    t_system_invalidated = NOW(), updated_at = NOW()
                WHERE user_id = $1
                  AND scope = 'session'
                  AND is_valid = TRUE
                  AND t_valid_start < NOW() - ($2 || ' hours')::interval
                """,
                user_id, str(older_than_hours),
            )
        expired = int(result.split()[-1])
        logger.info(
            "Stale session memories expired [user_id=%s count=%d]", user_id, expired
        )
        return expired

    async def get_stale_presented_questions(
        self,
        user_id: str,
        stale_days: int,
    ) -> list[ClarificationQuestion]:
        """
        Return PENDING NORMAL/LOW questions that were presented to the user
        more than ``stale_days`` days ago.  CRITICAL questions are excluded.
        """
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM clarification_questions
                WHERE user_id = $1
                  AND status = 'pending'
                  AND priority != 'critical'
                  AND presented_to_user = TRUE
                  AND presented_at < NOW() - ($2 || ' days')::interval
                ORDER BY presented_at ASC
                """,
                user_id, str(stale_days),
            )
        return [_row_to_question(r) for r in rows]

    async def get_memories_for_question_gen(
        self,
        user_id: str,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        """
        Return the most-important recent valid memories for a user,
        used as input to the question-generation pass.
        """
        async with self.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM memory_records
                WHERE user_id = $1 AND is_valid = TRUE
                ORDER BY importance DESC, created_at DESC
                LIMIT $2
                """,
                user_id, limit,
            )
        return [_row_to_memory(r) for r in rows]

    async def question_exists_similar(
        self,
        user_id: str,
        question_text: str,
    ) -> bool:
        """
        Exact-match deduplication guard: return True if a pending question
        with identical text already exists for the user.
        (Cosine dedup is handled in the service layer using embeddings.)
        """
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT 1 FROM clarification_questions
                WHERE user_id = $1 AND status = 'pending' AND question = $2
                LIMIT 1
                """,
                user_id, question_text,
            )
        return row is not None

    async def bump_importance(
        self,
        memory_id: UUID,
        delta: float = 0.05,
        cap: float = 1.0,
    ) -> None:
        """Nudge memory importance upward by ``delta``, capped at ``cap``."""
        async with self.acquire() as conn:
            await conn.execute(
                """
                UPDATE memory_records
                SET importance = LEAST($2, importance + $3), updated_at = NOW()
                WHERE id = $1
                """,
                memory_id, cap, delta,
            )

    # ─────────────────────────────────────────────────────────────
    # API keys
    # ─────────────────────────────────────────────────────────────

    async def create_api_key(
        self,
        name: str,
        user_id: str,
        key_hash: str,
        key_prefix: str,
        scope: ApiKeyScope = ApiKeyScope.USER,
    ) -> ApiKeyRecord:
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO api_keys (name, user_id, key_hash, key_prefix, scope)
                VALUES ($1, $2, $3, $4, $5)
                RETURNING *
                """,
                name, user_id, key_hash, key_prefix, scope,
            )
        assert row is not None
        return ApiKeyRecord(
            id=row["id"],
            name=row["name"],
            user_id=row["user_id"],
            key_prefix=row["key_prefix"],
            scope=row["scope"],
            created_at=row["created_at"],
            last_used_at=row["last_used_at"],
            revoked_at=row["revoked_at"],
        )

    async def list_api_keys(self, user_id: Optional[str] = None) -> list[ApiKeyRecord]:
        async with self.acquire() as conn:
            if user_id:
                rows = await conn.fetch(
                    "SELECT * FROM api_keys WHERE user_id=$1 ORDER BY created_at DESC",
                    user_id,
                )
            else:
                rows = await conn.fetch(
                    "SELECT * FROM api_keys ORDER BY created_at DESC"
                )
        return [
            ApiKeyRecord(
                id=r["id"],
                name=r["name"],
                user_id=r["user_id"],
                key_prefix=r["key_prefix"],
                scope=r["scope"],
                created_at=r["created_at"],
                last_used_at=r["last_used_at"],
                revoked_at=r["revoked_at"],
            )
            for r in rows
        ]

    async def revoke_api_key(self, key_id: UUID) -> bool:
        async with self.acquire() as conn:
            result = await conn.execute(
                "UPDATE api_keys SET revoked_at=NOW() WHERE id=$1 AND revoked_at IS NULL",
                key_id,
            )
        return result.split()[-1] != "0"

    async def validate_api_key(self, key_hash: str) -> Optional[ApiKeyRecord]:
        """Return the ApiKeyRecord if the hash matches an active key, else None.
        Updates last_used_at as a side-effect."""
        async with self.acquire() as conn:
            row = await conn.fetchrow(
                """
                UPDATE api_keys
                SET last_used_at = NOW()
                WHERE key_hash = $1 AND revoked_at IS NULL
                RETURNING *
                """,
                key_hash,
            )
        if row is None:
            return None
        return ApiKeyRecord(
            id=row["id"],
            name=row["name"],
            user_id=row["user_id"],
            key_prefix=row["key_prefix"],
            scope=row["scope"],
            created_at=row["created_at"],
            last_used_at=row["last_used_at"],
            revoked_at=row["revoked_at"],
        )


# ─────────────────────────────────────────────────────────────
# Row → model helpers
# ─────────────────────────────────────────────────────────────

def _row_to_memory(row: asyncpg.Record) -> MemoryRecord:
    d: dict[str, Any] = {k: v for k, v in row.items()}
    d["tag_confidence"] = json.loads(d["tag_confidence"]) if d.get("tag_confidence") else {}
    source_ids: list[str] = d.get("source_memory_ids") or []
    d["source_memory_ids"] = [UUID(x) for x in source_ids]
    contradicts: list[str] = d.get("contradicts") or []
    d["contradicts"] = [UUID(x) for x in contradicts]
    if d.get("superseded_by"):
        d["superseded_by"] = UUID(str(d["superseded_by"]))
    return MemoryRecord(**d)


def _row_to_job(row: asyncpg.Record) -> IngestionJob:
    d: dict[str, Any] = {k: v for k, v in row.items()}
    d["payload"] = json.loads(d["payload"]) if d.get("payload") else {}
    return IngestionJob(**d)


def _row_to_question(row: asyncpg.Record) -> ClarificationQuestion:
    d: dict[str, Any] = {k: v for k, v in row.items()}
    source_ids: list[str] = d.get("source_memory_ids") or []
    d["source_memory_ids"] = [UUID(x) for x in source_ids]
    return ClarificationQuestion(**d)
