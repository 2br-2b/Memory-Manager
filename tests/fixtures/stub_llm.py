"""
Stub LLM provider for integration and unit tests.
Returns deterministic fixture responses — no real LLM needed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

FIXTURES_PATH = Path(__file__).parent / "llm_responses.json"


class StubLLMProvider:
    """
    Drop-in replacement for PipelineLLMProvider in tests.
    Reads responses from tests/fixtures/llm_responses.json.

    Matching logic:
      1. Try exact match on user message content
      2. Fall back to "default" entry for that operation type
      3. Fall back to returning empty list / empty dict
    """

    def __init__(self) -> None:
        self._fixtures: dict[str, Any] = json.loads(FIXTURES_PATH.read_text())
        self._calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
        job_id: str | None = None,
        stage: str | None = None,
        mcp_servers_used: list[str] | None = None,
    ) -> Any:
        self._calls.append({"system": system, "user": user, "job_id": job_id})

        # Determine operation from system prompt keywords
        if "extraction" in system.lower() or "extract" in system.lower():
            op = "extract"
        elif "contradiction" in system.lower() or "contradict" in system.lower():
            op = "contradict"
        elif "tagging" in system.lower() or "tag" in system.lower():
            op = "tag"
        else:
            return []

        bucket: dict[str, Any] = self._fixtures.get(op, {})

        # Try to find a matching fixture by looking for key phrases in user message
        for key, response in bucket.items():
            if key != "default" and key.lower() in user.lower():
                return response

        return bucket.get("default", [] if op == "extract" else {"tags": [], "new_tags": [], "contradictions": []})

    async def complete(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
        job_id: str | None = None,
    ) -> str:
        return "ok"

    async def health_check(self) -> bool:
        return True

    @property
    def calls(self) -> list[dict[str, Any]]:
        return self._calls

    def reset_calls(self) -> None:
        self._calls = []
