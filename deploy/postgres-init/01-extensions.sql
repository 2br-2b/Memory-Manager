-- Runs once when the Postgres data directory is first initialised.
-- Creates extensions required by PersisTag.
-- pgvector is NOT needed — all vector ops go through Qdrant.
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS "pg_trgm";
