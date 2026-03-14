"""Initial schema

Revision ID: 001
Create Date: 2026-01-01 00:00:00
"""
from alembic import op
import sqlalchemy as sa

revision = "001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";

-- ─────────────────────────────────────────────────────────────
-- Episodic log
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
CREATE INDEX idx_episodic_pending ON episodic_log (processed, importance_flag)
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

-- Tag closure table: efficient subtree queries
CREATE TABLE tag_closure (
    ancestor_path   TEXT NOT NULL REFERENCES tag_nodes(path),
    descendant_path TEXT NOT NULL REFERENCES tag_nodes(path),
    depth           INTEGER NOT NULL,
    PRIMARY KEY (ancestor_path, descendant_path)
);
CREATE INDEX idx_closure_ancestor   ON tag_closure (ancestor_path);
CREATE INDEX idx_closure_descendant ON tag_closure (descendant_path);

-- Trigger: populate closure on tag insert
CREATE OR REPLACE FUNCTION insert_tag_closure() RETURNS TRIGGER AS $$
BEGIN
    INSERT INTO tag_closure (ancestor_path, descendant_path, depth)
    VALUES (NEW.path, NEW.path, 0);
    IF NEW.parent_path IS NOT NULL THEN
        INSERT INTO tag_closure (ancestor_path, descendant_path, depth)
        SELECT tc.ancestor_path, NEW.path, tc.depth + 1
        FROM tag_closure tc WHERE tc.descendant_path = NEW.parent_path;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER trg_insert_tag_closure
    AFTER INSERT ON tag_nodes
    FOR EACH ROW EXECUTE FUNCTION insert_tag_closure();

-- Trigger: NOTIFY on tag changes (invalidates in-process caches)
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
    memory_type             TEXT NOT NULL CHECK (memory_type IN ('episodic', 'semantic', 'reflection')),
    content                 TEXT NOT NULL,
    summary                 TEXT,
    keywords                TEXT[] NOT NULL DEFAULT '{}',
    tags                    TEXT[] NOT NULL DEFAULT '{}',
    tag_confidence          JSONB NOT NULL DEFAULT '{}',
    t_valid_start           TIMESTAMPTZ NOT NULL,
    t_valid_end             TIMESTAMPTZ,
    t_system_created        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    t_system_invalidated    TIMESTAMPTZ,
    is_valid                BOOLEAN NOT NULL DEFAULT TRUE,
    importance              FLOAT NOT NULL DEFAULT 0.5 CHECK (importance BETWEEN 0 AND 1),
    pinned                  BOOLEAN NOT NULL DEFAULT FALSE,
    access_count            INTEGER NOT NULL DEFAULT 0,
    last_accessed           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source_text             TEXT,
    source_memory_ids       TEXT[] NOT NULL DEFAULT '{}',
    superseded_by           UUID REFERENCES memory_records(id),
    contradicts             TEXT[] NOT NULL DEFAULT '{}',
    contradiction_checked   BOOLEAN NOT NULL DEFAULT FALSE,
    contradiction_strategy  TEXT NOT NULL DEFAULT 'invalidate_old',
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
CREATE INDEX idx_memory_pinned       ON memory_records (user_id, pinned) WHERE pinned = TRUE;
CREATE INDEX idx_memory_unsynced     ON memory_records (qdrant_synced) WHERE qdrant_synced = FALSE;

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
-- Ingestion job queue
-- ─────────────────────────────────────────────────────────────
CREATE TABLE ingestion_jobs (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    user_id         TEXT NOT NULL,
    session_id      TEXT,
    priority        INTEGER NOT NULL DEFAULT 2 CHECK (priority BETWEEN 1 AND 3),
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
CREATE INDEX idx_job_queue ON ingestion_jobs (priority, created_at)
    WHERE status = 'queued';
CREATE INDEX idx_job_user  ON ingestion_jobs (user_id, created_at DESC);

-- ─────────────────────────────────────────────────────────────
-- BM25 IDF table
-- ─────────────────────────────────────────────────────────────
CREATE TABLE bm25_idf (
    token_hash      BIGINT PRIMARY KEY,
    token           TEXT NOT NULL,
    doc_frequency   INTEGER NOT NULL DEFAULT 1,
    idf_score       FLOAT NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ─────────────────────────────────────────────────────────────
-- Consolidation runs
-- ─────────────────────────────────────────────────────────────
CREATE TABLE consolidation_runs (
    id                  UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    triggered_by        TEXT NOT NULL DEFAULT 'manual',
    status              TEXT NOT NULL DEFAULT 'running'
                            CHECK (status IN ('running', 'done', 'failed')),
    tags_merged         INTEGER NOT NULL DEFAULT 0,
    tags_split          INTEGER NOT NULL DEFAULT 0,
    tags_deprecated     INTEGER NOT NULL DEFAULT 0,
    reflections_created INTEGER NOT NULL DEFAULT 0,
    error_message       TEXT,
    started_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at        TIMESTAMPTZ
);
""")


def downgrade() -> None:
    op.execute("""
DROP TABLE IF EXISTS consolidation_runs CASCADE;
DROP TABLE IF EXISTS bm25_idf CASCADE;
DROP TABLE IF EXISTS ingestion_jobs CASCADE;
DROP TABLE IF EXISTS memory_records CASCADE;
DROP TABLE IF EXISTS tag_closure CASCADE;
DROP TABLE IF EXISTS tag_nodes CASCADE;
DROP TABLE IF EXISTS episodic_log CASCADE;
""")
