"""
Pipeline LLM provider.

Uses LiteLLM to route to any supported model. This is used ONLY for
MemoryWeave's internal pipeline work (extraction, tagging, contradiction
detection, consolidation). It is NOT the host LLM.

Supported model strings (set via MEMORYWEAVE_PIPELINE_LLM__MODEL):
    ollama/llama3.1:8b
    ollama/llama3.2:3b
    openai/gpt-4o-mini
    anthropic/claude-haiku-4-5
    groq/llama-3.1-8b-instant
    openrouter/meta-llama/llama-3.1-8b-instruct
    gemini/gemini-1.5-flash

See https://docs.litellm.ai/docs/providers for the full list.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import litellm
from litellm import ModelResponse

from memoryweave.config import PipelineLLMSettings

logger = logging.getLogger(__name__)

# Suppress LiteLLM's verbose logging unless trace mode is on
litellm.suppress_debug_info = True

_LOG_DIR = Path("logs") / "llm"


def _write_llm_log(
    call_type: str,
    system: str,
    user: str,
    response: str,
    model: str,
) -> None:
    """Write a single LLM call to a timestamped JSON file in logs/llm/."""
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc)
    filename = f"{ts.strftime('%Y%m%dT%H%M%S_%f')}_{call_type}.json"
    entry = {
        "timestamp": ts.isoformat(),
        "call_type": call_type,
        "model": model,
        "system": system,
        "user": user,
        "response": response,
    }
    (_LOG_DIR / filename).write_text(json.dumps(entry, indent=2, ensure_ascii=False))


async def _call_acompletion(**kwargs: Any) -> ModelResponse:
    """Thin typed wrapper around litellm.acompletion to isolate Unknown-typed stubs."""
    fn: Any = getattr(litellm, "acompletion")
    result = await fn(**kwargs)
    return cast(ModelResponse, result)


class PipelineLLMProvider:
    """
    Wraps LiteLLM for MemoryWeave's internal pipeline calls.
    All methods return parsed Python objects (not raw strings).
    """

    def __init__(self, settings: PipelineLLMSettings, trace: bool = False):
        self.settings = settings
        self._trace = trace
        self._kwargs: dict[str, Any] = {
            "model": settings.model,
            "temperature": settings.temperature,
            "timeout": settings.timeout_seconds,
            "num_retries": settings.max_retries,
        }
        if settings.api_base:
            self._kwargs["api_base"] = settings.api_base
        if settings.api_key:
            self._kwargs["api_key"] = settings.api_key

    async def complete(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
    ) -> str:
        """Raw completion — returns the assistant message content as a string."""
        response = await _call_acompletion(
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=max_tokens,
            **self._kwargs,
        )
        content = response.choices[0].message.content
        result = content.strip() if content is not None else ""
        if self._trace:
            _write_llm_log("complete", system, user, result, self.settings.model)
        return result

    async def complete_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
    ) -> Any:
        """
        Complete and parse JSON from the response.
        Strips markdown code fences if present.
        Retries once with an error-correction prompt if parsing fails.
        """
        raw = await self.complete(system, user, max_tokens)
        parsed = _try_parse_json(raw)
        if parsed is not None:
            return parsed

        # Retry with correction prompt
        logger.warning("JSON parse failed on first attempt, retrying with correction")
        correction = (
            f"Your previous response could not be parsed as JSON:\n\n{raw}\n\n"
            "Please respond with ONLY valid JSON, no markdown, no explanation."
        )
        raw2 = await self.complete(system, correction, max_tokens)
        parsed2 = _try_parse_json(raw2)
        if parsed2 is not None:
            return parsed2

        logger.error("JSON parse failed after retry [raw=%s]", raw2)
        raise ValueError(f"LLM did not return valid JSON after retry: {raw2[:200]}")

    async def health_check(self) -> bool:
        try:
            await self.complete("You are a health check.", "Reply with: ok", max_tokens=5)
            return True
        except Exception as e:
            logger.warning("Pipeline LLM health check failed [error=%s]", e)
            return False


def _try_parse_json(text: str) -> Any:
    """Strip markdown fences and attempt JSON parse. Returns None on failure."""
    # Strip ```json ... ``` or ``` ... ```
    text = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.MULTILINE)
    text = re.sub(r"\s*```$", "", text.strip(), flags=re.MULTILINE)
    text = text.strip()
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        return None
