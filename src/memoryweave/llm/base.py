"""
LLM provider protocol — the interface that both PipelineLLMProvider
and test stubs must satisfy.
"""
from __future__ import annotations

from typing import Any, Protocol


class LLMProvider(Protocol):
    async def complete(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
        job_id: str | None = None,
    ) -> str: ...

    async def complete_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
        job_id: str | None = None,
        stage: str | None = None,
        mcp_servers_used: list[str] | None = None,
    ) -> Any: ...

    async def health_check(self) -> bool: ...
