"""
Background ingestion worker.
Polls Postgres job queue with SKIP LOCKED, processes jobs sequentially.
Multiple workers run concurrently as asyncio tasks.
"""
from __future__ import annotations

import asyncio
import logging
import time

from memoryweave.config import IngestionSettings
from memoryweave.processing.embedding import EmbeddingProvider
from memoryweave.processing.sparse import BM25SparseEncoder
from memoryweave.services.ingestion import IngestionService
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.qdrant import QdrantStore

logger = logging.getLogger(__name__)


class IngestionWorker:
    def __init__(
        self,
        settings: IngestionSettings,
        postgres: PostgresStore,
        ingestion_service: IngestionService,
        worker_id: int = 0,
    ):
        self.settings = settings
        self.postgres = postgres
        self.ingestion_service = ingestion_service
        self.worker_id = worker_id
        self._running = False

    async def run(self) -> None:
        self._running = True
        logger.info("Ingestion worker started [worker_id=%s]", self.worker_id)

        while self._running:
            try:
                job = await self.postgres.claim_next_job()
                if job is None:
                    await asyncio.sleep(self.settings.queue_poll_interval_ms / 1000)
                    continue

                logger.debug(
                    "Processing job [job_id=%s user_id=%s worker_id=%s]",
                    job.id, job.user_id, self.worker_id,
                )

                try:
                    t0 = time.monotonic()
                    facts = await self.ingestion_service.process_job(job)
                    await self.postgres.complete_job(job.id, facts)
                    from memoryweave.metrics import ingestion_duration_seconds, ingestion_facts_total
                    ingestion_duration_seconds.observe(time.monotonic() - t0)
                    if facts:
                        ingestion_facts_total.labels(user_id=job.user_id).inc(facts)
                    logger.info("Job complete [job_id=%s facts_extracted=%s]", job.id, facts)
                except Exception as e:
                    delay = 30 * (2 ** min(job.retry_count, 4))  # cap at ~8 min
                    if job.retry_count < 3:
                        await self.postgres.fail_job(job.id, str(e), requeue_delay_seconds=delay)
                        logger.warning(
                            "Job failed, requeuing [job_id=%s retry=%s delay=%s error=%s]",
                            job.id, job.retry_count + 1, delay, e,
                        )
                    else:
                        await self.postgres.fail_job(job.id, str(e))
                        logger.error("Job failed permanently [job_id=%s error=%s]", job.id, e)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Worker crash [worker_id=%s error=%s]", self.worker_id, e)
                await asyncio.sleep(1)

        logger.info("Ingestion worker stopped [worker_id=%s]", self.worker_id)

    def stop(self) -> None:
        self._running = False


async def periodic_qdrant_resync(postgres: PostgresStore, qdrant: QdrantStore, embedder: EmbeddingProvider, sparse_encoder: BM25SparseEncoder) -> None:
    """
    Background task: re-attempt Qdrant upserts for memories where qdrant_synced=False.
    Runs every 5 minutes.
    """
    while True:
        try:
            await asyncio.sleep(300)
            pending = await postgres.get_unsynced_memories(limit=100)
            synced = 0
            for memory in pending:
                try:
                    dense = await embedder.embed_one(memory.content)
                    sparse = sparse_encoder.encode(memory.content)
                    await qdrant.upsert_memory(memory, dense, sparse)
                    await postgres.mark_qdrant_synced(memory.id)
                    synced += 1
                except Exception:
                    pass
            if synced:
                logger.info("Qdrant resync complete [synced=%s]", synced)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("Resync task error [error=%s]", e)
