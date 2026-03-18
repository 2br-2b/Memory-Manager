"""Schema v2 — users, clarification questions, memory classification fields

Revision ID: 002
Create Date: 2026-03-16
"""
from alembic import op

revision = "002"
down_revision = "001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
-- ─────────────────────────────────────────────────────────────
-- Users table
-- ─────────────────────────────────────────────────────────────
CREATE TABLE users (
    id                      UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    external_id             TEXT NOT NULL UNIQUE,
    total_turns_ingested    BIGINT NOT NULL DEFAULT 0,
    total_bytes_ingested    BIGINT NOT NULL DEFAULT 0,
    total_memories_stored   BIGINT NOT NULL DEFAULT 0,
    -- Per-user question settings (NULL = use global config default)
    max_active_questions    INTEGER,
    question_stale_days     INTEGER,
    max_question_length     INTEGER,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_users_external_id ON users (external_id);

-- ─────────────────────────────────────────────────────────────
-- Clarification questions
-- ─────────────────────────────────────────────────────────────
CREATE TABLE clarification_questions (
    id                          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id                     TEXT NOT NULL,
    question                    TEXT NOT NULL,
    context                     TEXT,
    source_memory_ids           TEXT[] NOT NULL DEFAULT '{}',
    priority                    TEXT NOT NULL DEFAULT 'normal'
                                    CHECK (priority IN ('critical', 'normal', 'low')),
    status                      TEXT NOT NULL DEFAULT 'pending'
                                    CHECK (status IN ('pending', 'answered', 'dismissed', 'auto_answered')),
    presented_to_user           BOOLEAN NOT NULL DEFAULT FALSE,
    presented_at                TIMESTAMPTZ,
    auto_answerable             BOOLEAN NOT NULL DEFAULT FALSE,
    mcp_tool_hint               TEXT,
    auto_answer_attempted       BOOLEAN NOT NULL DEFAULT FALSE,
    auto_answer_attempted_at    TIMESTAMPTZ,
    answered_at                 TIMESTAMPTZ,
    answer                      TEXT,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX idx_questions_user_status ON clarification_questions (user_id, status)
    WHERE status = 'pending';
CREATE INDEX idx_questions_user_id ON clarification_questions (user_id, created_at DESC);

-- ─────────────────────────────────────────────────────────────
-- New columns on episodic_log
-- ─────────────────────────────────────────────────────────────
ALTER TABLE episodic_log
    ADD COLUMN IF NOT EXISTS content_hash TEXT,
    ADD COLUMN IF NOT EXISTS storage_bytes INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_episodic_hash ON episodic_log (user_id, content_hash)
    WHERE content_hash IS NOT NULL;

-- ─────────────────────────────────────────────────────────────
-- New classification columns on memory_records
-- ─────────────────────────────────────────────────────────────
ALTER TABLE memory_records
    ADD COLUMN IF NOT EXISTS epistemological_status TEXT NOT NULL DEFAULT 'fact'
        CHECK (epistemological_status IN ('fact', 'opinion', 'belief', 'preference', 'hypothesis', 'intention')),
    ADD COLUMN IF NOT EXISTS memory_category TEXT NOT NULL DEFAULT 'uncategorized'
        CHECK (memory_category IN (
            'trait', 'state', 'value', 'goal', 'anti_goal', 'relationship',
            'event', 'procedure', 'environment', 'skill', 'constraint',
            'habit', 'identity', 'knowledge', 'uncategorized'
        )),
    ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'global'
        CHECK (scope IN ('global', 'session')),
    ADD COLUMN IF NOT EXISTS source_type TEXT NOT NULL DEFAULT 'conversation'
        CHECK (source_type IN ('conversation', 'note', 'document', 'mcp_tool', 'web', 'system')),
    ADD COLUMN IF NOT EXISTS source_mcp_tool TEXT,
    ADD COLUMN IF NOT EXISTS source_document_id TEXT;

CREATE INDEX IF NOT EXISTS idx_memory_scope ON memory_records (user_id, scope);
CREATE INDEX IF NOT EXISTS idx_memory_category ON memory_records (user_id, memory_category);

-- ─────────────────────────────────────────────────────────────
-- Rename project → projects in tag seed data (data migration)
-- ─────────────────────────────────────────────────────────────

-- Disable triggers on both tables first so FK checks don't fire
-- while the data is temporarily inconsistent during the rename.
ALTER TABLE tag_closure DISABLE TRIGGER ALL;
ALTER TABLE tag_nodes DISABLE TRIGGER ALL;

-- Rename the nodes first (tag_closure FKs reference tag_nodes.path)
UPDATE tag_nodes SET
    path = REPLACE(path, 'project', 'projects'),
    label = CASE WHEN path = 'project' THEN 'projects' ELSE label END,
    parent_path = REPLACE(parent_path, 'project', 'projects')
WHERE path LIKE 'project%';

UPDATE tag_nodes SET deprecated_replaced_by = REPLACE(deprecated_replaced_by, 'project', 'projects')
WHERE deprecated_replaced_by LIKE 'project%';

-- Now update the closure table to match the renamed paths
UPDATE tag_closure SET ancestor_path = 'projects'            WHERE ancestor_path = 'project';
UPDATE tag_closure SET descendant_path = 'projects'          WHERE descendant_path = 'project';
UPDATE tag_closure SET ancestor_path = 'projects.status'     WHERE ancestor_path = 'project.status';
UPDATE tag_closure SET descendant_path = 'projects.status'   WHERE descendant_path = 'project.status';
UPDATE tag_closure SET ancestor_path = 'projects.goals'      WHERE ancestor_path = 'project.goals';
UPDATE tag_closure SET descendant_path = 'projects.goals'    WHERE descendant_path = 'project.goals';
UPDATE tag_closure SET ancestor_path = 'projects.technical'  WHERE ancestor_path = 'project.technical';
UPDATE tag_closure SET descendant_path = 'projects.technical' WHERE descendant_path = 'project.technical';

ALTER TABLE tag_nodes ENABLE TRIGGER ALL;
ALTER TABLE tag_closure ENABLE TRIGGER ALL;

-- Update any memory records that reference the old project tag paths
UPDATE memory_records SET
    tags = ARRAY(
        SELECT REPLACE(t, 'project', 'projects') FROM unnest(tags) t
        WHERE t LIKE 'project%'
        UNION ALL
        SELECT t FROM unnest(tags) t WHERE t NOT LIKE 'project%'
    )
WHERE tags && ARRAY['project', 'project.status', 'project.goals', 'project.technical'];

-- ─────────────────────────────────────────────────────────────
-- Seed new tag subtrees if not already present
-- (source.* and context.system.* — protected from consolidation)
-- ─────────────────────────────────────────────────────────────

INSERT INTO tag_nodes (path, label, parent_path, description, depth)
VALUES
    ('source', 'source', NULL, 'Where this memory came from', 0),
    ('source.conversation', 'conversation', 'source', 'From a direct user conversation', 1),
    ('source.web-search', 'web-search', 'source', 'From a web search (any search MCP tool)', 1),
    ('source.notes', 'notes', 'source', 'From user-provided notes or documents', 1),
    ('source.document', 'document', 'source', 'From an uploaded or linked document', 1),
    ('source.system', 'system', 'source', 'System-generated (pipeline, migration, etc.)', 1),
    ('source.mcp', 'mcp', 'source', 'From an MCP tool call (generic)', 1),
    ('context', 'context', NULL, 'Context tags', 0),
    ('context.system', 'system', 'context', 'Which AI system/app the user was in', 1),
    ('context.system.claude-code', 'claude-code', 'context.system', 'Claude Code CLI', 2),
    ('context.system.claude-desktop', 'claude-desktop', 'context.system', 'Claude Desktop app', 2),
    ('context.system.cursor', 'cursor', 'context.system', 'Cursor IDE', 2),
    ('context.system.n8n', 'n8n', 'context.system', 'n8n workflow automation', 2),
    ('context.system.web', 'web', 'context.system', 'Claude web interface', 2)
ON CONFLICT (path) DO NOTHING;
""")


def downgrade() -> None:
    op.execute("""
-- Remove new tag subtrees
DELETE FROM tag_closure WHERE ancestor_path IN (
    SELECT path FROM tag_nodes WHERE path LIKE 'source%' OR path LIKE 'context.system%'
);
DELETE FROM tag_nodes WHERE path LIKE 'source%' OR path LIKE 'context%';

-- Reverse classification columns
ALTER TABLE memory_records
    DROP COLUMN IF EXISTS epistemological_status,
    DROP COLUMN IF EXISTS memory_category,
    DROP COLUMN IF EXISTS scope,
    DROP COLUMN IF EXISTS source_type,
    DROP COLUMN IF EXISTS source_mcp_tool,
    DROP COLUMN IF EXISTS source_document_id;

-- Reverse episodic_log columns
ALTER TABLE episodic_log
    DROP COLUMN IF EXISTS content_hash,
    DROP COLUMN IF EXISTS storage_bytes;

-- Drop new tables
DROP TABLE IF EXISTS clarification_questions CASCADE;
DROP TABLE IF EXISTS users CASCADE;
""")
