"""
Embedding providers for dense vector generation.

Two implementations:
  - OpenAICompatEmbeddingProvider: works with Ollama, OpenAI, vLLM, LM Studio
  - SentenceTransformerEmbeddingProvider: fully local, no external API needed

Configure via:
    MEMORYWEAVE_EMBEDDING__PROVIDER=openai_compat
    MEMORYWEAVE_EMBEDDING__BASE_URL=http://ollama:11434/v1
    MEMORYWEAVE_EMBEDDING__MODEL=nomic-embed-text
    MEMORYWEAVE_EMBEDDING__DIMENSION=768

LRU cache
---------
embed_one() results are cached in an in-process LRU keyed on the raw text
string.  The cache size is controlled by MEMORYWEAVE_EMBEDDING__CACHE_SIZE
(default 1024, 0 = disabled).  Hits/misses are tracked via Prometheus counters
in memoryweave.metrics.
"""
from __future__ import annotations

import asyncio
import math
from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import Any
from concurrent.futures import ThreadPoolExecutor

from more_itertools import chunked
from openai import AsyncOpenAI

from memoryweave.config import EmbeddingProviderType, EmbeddingSettings


class EmbeddingProvider(ABC):
    @property
    @abstractmethod
    def dimension(self) -> int: ...

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]


class CachedEmbeddingProvider(EmbeddingProvider):
    """
    Wraps any EmbeddingProvider with an in-process LRU cache for embed_one().

    Only single-text lookups are cached; batch embed() calls bypass the cache
    so that bulk ingestion never causes cache thrash.
    """

    def __init__(self, inner: EmbeddingProvider, cache_size: int = 1024) -> None:
        self._inner = inner
        self._cache_size = cache_size
        self._cache: OrderedDict[str, list[float]] = OrderedDict()

    @property
    def dimension(self) -> int:
        return self._inner.dimension

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await self._inner.embed(texts)

    async def embed_one(self, text: str) -> list[float]:
        if self._cache_size == 0:
            return await self._inner.embed_one(text)

        if text in self._cache:
            self._cache.move_to_end(text)
            from memoryweave.metrics import embedding_cache_hits_total
            embedding_cache_hits_total.inc()
            return self._cache[text]

        from memoryweave.metrics import embedding_cache_misses_total
        embedding_cache_misses_total.inc()
        vec = await self._inner.embed_one(text)
        self._cache[text] = vec
        if len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)
        return vec


class OpenAICompatEmbeddingProvider(EmbeddingProvider):
    """
    Works with any OpenAI-compatible /v1/embeddings endpoint.
    Tested with: Ollama (nomic-embed-text), OpenAI, vLLM.
    """

    def __init__(self, settings: EmbeddingSettings):
        self._dimension = settings.dimension
        self.batch_size = settings.batch_size
        self.model = settings.model
        self.client = AsyncOpenAI(
            base_url=settings.base_url,
            api_key=settings.api_key,
        )

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed(self, texts: list[str]) -> list[list[float]]:
        results: list[list[float]] = []
        for batch in chunked(texts, self.batch_size):
            response = await self.client.embeddings.create(
                input=list(batch),
                model=self.model,
            )
            for item in sorted(response.data, key=lambda x: x.index):
                vec = item.embedding
                norm = math.sqrt(sum(x * x for x in vec)) or 1.0
                results.append([x / norm for x in vec])
        return results


class SentenceTransformerEmbeddingProvider(EmbeddingProvider):
    """
    Fully local embedding — no external API needed.
    Runs in a thread pool to avoid blocking the async event loop.
    """

    def __init__(self, settings: EmbeddingSettings):
        from sentence_transformers import SentenceTransformer

        model_name = settings.model
        self.model = SentenceTransformer(model_name, device="cpu")
        self._dimension = self.model.get_sentence_embedding_dimension() or settings.dimension
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="embedder")

    @property
    def dimension(self) -> int:
        return self._dimension

    async def embed(self, texts: list[str]) -> list[list[float]]:
        loop = asyncio.get_event_loop()
        _encode: Any = getattr(self.model, "encode")
        result: list[list[float]] = await loop.run_in_executor(
            self._executor,
            lambda: _encode(
                texts, normalize_embeddings=True, show_progress_bar=False, convert_to_numpy=True
            ).tolist(),
        )
        return result


def make_embedding_provider(settings: EmbeddingSettings) -> EmbeddingProvider:
    if settings.provider == EmbeddingProviderType.SENTENCE_TRANSFORMERS:
        inner: EmbeddingProvider = SentenceTransformerEmbeddingProvider(settings)
    else:
        inner = OpenAICompatEmbeddingProvider(settings)
    if settings.cache_size > 0:
        return CachedEmbeddingProvider(inner, cache_size=settings.cache_size)
    return inner
