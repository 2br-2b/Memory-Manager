"""
Background ingestion worker.
Polls Postgres job queue with SKIP LOCKED, processes jobs sequentially.
Multiple workers run concurrently as asyncio tasks.
"""
from __future__ import annotations

import asyncio
import logging

from memoryweave.config import IngestionSettings
from memoryweave.services.ingestion import IngestionService
from memoryweave.storage.postgres import PostgresStore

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
        logger.info("Ingestion worker started", worker_id=self.worker_id)

        while self._running:
            try:
                job = await self.postgres.claim_next_job()
                if job is None:
                    await asyncio.sleep(self.settings.queue_poll_interval_ms / 1000)
                    continue

                logger.debug(
                    "Processing job",
                    job_id=str(job.id),
                    user_id=job.user_id,
                    worker_id=self.worker_id,
                )

                try:
                    facts = await self.ingestion_service.process_job(job)
                    await self.postgres.complete_job(job.id, facts)
                    logger.info(
                        "Job complete",
                        job_id=str(job.id),
                        facts_extracted=facts,
                    )
                except Exception as e:
                    delay = 30 * (2 ** min(job.retry_count, 4))  # cap at ~8 min
                    if job.retry_count < 3:
                        await self.postgres.fail_job(job.id, str(e), requeue_delay_seconds=delay)
                        logger.warning(
                            "Job failed, requeuing",
                            job_id=str(job.id),
                            retry=job.retry_count + 1,
                            delay=delay,
                            error=str(e),
                        )
                    else:
                        await self.postgres.fail_job(job.id, str(e))
                        logger.error(
                            "Job failed permanently",
                            job_id=str(job.id),
                            error=str(e),
                        )

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error("Worker crash", worker_id=self.worker_id, error=str(e))
                await asyncio.sleep(1)

        logger.info("Ingestion worker stopped", worker_id=self.worker_id)

    def stop(self) -> None:
        self._running = False


async def periodic_qdrant_resync(postgres: PostgresStore, qdrant, embedder, sparse_encoder) -> None:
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
                logger.info("Qdrant resync complete", synced=synced)
        except asyncio.CancelledError:
            break
        except Exception as e:
            logger.error("Resync task error", error=str(e))
