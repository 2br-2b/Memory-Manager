"""
Prometheus metrics for MemoryWeave.

All metrics are registered once at module import time.
Instrument ingestion latency, retrieval latency, and job queue depth.

Exposed at GET /metrics (plain text, Prometheus format).
The /metrics path is added to _PUBLIC_PREFIXES in auth.py so it is
accessible without authentication (standard Prometheus scrape pattern).
"""
from __future__ import annotations

from prometheus_client import (
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    CONTENT_TYPE_LATEST,
    REGISTRY,
)

__all__ = [
    "CONTENT_TYPE_LATEST",
    "generate_latest",
    "REGISTRY",
    "ingestion_turns_total",
    "ingestion_facts_total",
    "ingestion_duration_seconds",
    "retrieval_duration_seconds",
    "retrieval_results_total",
    "job_queue_depth",
    "embedding_cache_hits_total",
    "embedding_cache_misses_total",
]
# (ingestion_facts_total and ingestion_duration_seconds are used by jobs/worker.py)

# ── Ingestion ────────────────────────────────────────────────

ingestion_turns_total = Counter(
    "memoryweave_ingestion_turns_total",
    "Total conversation turns submitted for ingestion.",
    ["user_id"],
)

ingestion_facts_total = Counter(
    "memoryweave_ingestion_facts_total",
    "Total facts extracted and stored by the ingestion pipeline.",
    ["user_id"],
)

ingestion_duration_seconds = Histogram(
    "memoryweave_ingestion_duration_seconds",
    "End-to-end latency of the 5-stage ingestion pipeline per job.",
    buckets=[0.1, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0],
)

# ── Retrieval ────────────────────────────────────────────────

retrieval_duration_seconds = Histogram(
    "memoryweave_retrieval_duration_seconds",
    "Latency of hybrid retrieval + reranking + MMR selection.",
    buckets=[0.05, 0.1, 0.25, 0.5, 1.0, 2.5],
)

retrieval_results_total = Counter(
    "memoryweave_retrieval_results_total",
    "Total memory records returned by retrieval calls.",
    ["user_id"],
)

# ── Job queue ────────────────────────────────────────────────

job_queue_depth = Gauge(
    "memoryweave_job_queue_depth",
    "Number of pending ingestion jobs in the Postgres queue.",
)

# ── Embedding cache ──────────────────────────────────────────

embedding_cache_hits_total = Counter(
    "memoryweave_embedding_cache_hits_total",
    "Number of embedding cache hits (LRU).",
)

embedding_cache_misses_total = Counter(
    "memoryweave_embedding_cache_misses_total",
    "Number of embedding cache misses (LRU).",
)
