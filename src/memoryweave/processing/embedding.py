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
"""
from __future__ import annotations

import asyncio
import math
from abc import ABC, abstractmethod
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
        return SentenceTransformerEmbeddingProvider(settings)
    return OpenAICompatEmbeddingProvider(settings)
