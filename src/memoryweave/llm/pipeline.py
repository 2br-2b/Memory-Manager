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
from memoryweave.llm.mcp_registry import PipelineMCPRegistry

logger = logging.getLogger(__name__)

# Suppress LiteLLM's verbose logging unless trace mode is on
litellm.suppress_debug_info = True

# One folder per process startup — isolates log runs from each other
_SESSION_DIR = (
    Path("logs") / "llm" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
)


def _write_llm_log(
    call_type: str,
    system: str,
    user: str,
    response: str,
    model: str,
    job_id: str | None = None,
) -> None:
    """Write a single LLM call to a timestamped JSON file.

    Files are grouped under logs/llm/<session>/<job_id>/ when a job_id is
    provided, or logs/llm/<session>/ for ungrouped calls (e.g. health checks).
    """
    log_dir = _SESSION_DIR / job_id if job_id else _SESSION_DIR
    log_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc)
    filename = f"{ts.strftime('%H%M%S_%f')}_{call_type}.json"
    entry = {
        "timestamp": ts.isoformat(),
        "call_type": call_type,
        "job_id": job_id,
        "model": model,
        "system": system,
        "user": user,
        "response": response,
    }
    (log_dir / filename).write_text(json.dumps(entry, indent=2, ensure_ascii=False))


async def _call_acompletion(**kwargs: Any) -> ModelResponse:
    """Thin typed wrapper around litellm.acompletion to isolate Unknown-typed stubs."""
    fn: Any = getattr(litellm, "acompletion")
    result = await fn(**kwargs)
    return cast(ModelResponse, result)


class PipelineLLMProvider:
    """
    Wraps LiteLLM for MemoryWeave's internal pipeline calls.
    All methods return parsed Python objects (not raw strings).

    When a ``PipelineMCPRegistry`` is attached and MCP tools are available for
    the current stage, ``complete_json()`` runs a tool-calling loop: the LLM
    may call zero or more tools before returning its final JSON response.
    """

    def __init__(
        self,
        settings: PipelineLLMSettings,
        trace: bool = False,
        mcp_registry: PipelineMCPRegistry | None = None,
    ):
        self.settings = settings
        self._trace = trace
        self._mcp_registry = mcp_registry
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
        job_id: str | None = None,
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
            _write_llm_log("complete", system, user, result, self.settings.model, job_id)
        return result

    async def complete_json(
        self,
        system: str,
        user: str,
        max_tokens: int = 1000,
        job_id: str | None = None,
        stage: str | None = None,
        mcp_servers_used: list[str] | None = None,
    ) -> Any:
        """
        Complete and parse JSON from the response.

        When a ``PipelineMCPRegistry`` is attached and ``stage`` maps to
        available tools, runs a tool-calling loop before returning the final
        JSON result.  Falls back to a plain completion when no tools are
        configured for the stage.

        Strips markdown code fences if present.
        Retries once with an error-correction prompt if parsing fails.
        """
        # Tool-calling path: registry attached and tools available for this stage
        if self._mcp_registry is not None and stage is not None:
            tools = self._mcp_registry.tools_for_stage(stage)
            if tools:
                return await self._complete_json_with_tools(
                    system=system,
                    user=user,
                    max_tokens=max_tokens,
                    job_id=job_id,
                    tools=tools,
                    mcp_servers_used=mcp_servers_used,
                )

        # Plain path (no tools)
        raw = await self.complete(system, user, max_tokens, job_id=job_id)
        parsed = _try_parse_json(raw)
        if parsed is not None:
            return parsed

        # Retry with correction prompt
        logger.warning("JSON parse failed on first attempt, retrying with correction")
        correction = (
            f"Your previous response could not be parsed as JSON:\n\n{raw}\n\n"
            "Please respond with ONLY valid JSON, no markdown, no explanation."
        )
        raw2 = await self.complete(system, correction, max_tokens, job_id=job_id)
        parsed2 = _try_parse_json(raw2)
        if parsed2 is not None:
            return parsed2

        logger.error("JSON parse failed after retry [raw=%s]", raw2)
        raise ValueError(f"LLM did not return valid JSON after retry: {raw2[:200]}")

    async def _complete_json_with_tools(
        self,
        system: str,
        user: str,
        max_tokens: int,
        job_id: str | None,
        tools: list[Any],
        mcp_servers_used: list[str] | None = None,
    ) -> Any:
        """
        Tool-calling loop for pipeline MCP tools.

        The LLM may call zero or more tools before returning its final JSON
        response. Tool results are appended to the message history and the
        LLM continues until it emits a final structured response with no
        further tool calls (or the max-rounds limit is reached).
        """
        from memoryweave.llm.mcp_registry import ToolDefinition

        assert self._mcp_registry is not None  # guaranteed by caller

        litellm_tools = [
            t.to_litellm_tool()
            for t in tools
            if isinstance(t, ToolDefinition)
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

        settings = self.settings
        max_rounds: int = getattr(settings, "tool_call_max_rounds", 10)

        for round_num in range(max_rounds):
            response = await _call_acompletion(
                messages=messages,
                tools=litellm_tools,
                tool_choice="auto",
                max_tokens=max_tokens,
                **self._kwargs,
            )
            choice = response.choices[0]
            msg = choice.message

            # If the LLM returned content with no tool calls, we're done
            tool_calls: list[Any] = getattr(msg, "tool_calls", None) or []
            if not tool_calls:
                content = msg.content
                raw = content.strip() if content is not None else ""
                if self._trace:
                    _write_llm_log(
                        "complete_json_tools", system, user, raw,
                        self.settings.model, job_id,
                    )
                parsed = _try_parse_json(raw)
                if parsed is not None:
                    return parsed
                # Fallback: retry without tools
                logger.warning(
                    "JSON parse failed in tool-loop response [round=%d], retrying",
                    round_num,
                )
                correction = (
                    f"Your previous response could not be parsed as JSON:\n\n{raw}\n\n"
                    "Please respond with ONLY valid JSON, no markdown, no explanation."
                )
                messages.append({"role": "assistant", "content": raw})
                messages.append({"role": "user", "content": correction})
                continue

            # Append assistant message with tool_calls so the history is valid
            messages.append(
                {
                    "role": "assistant",
                    "content": msg.content,
                    "tool_calls": [tc.model_dump() for tc in tool_calls],
                }
            )

            # Execute each tool call and append results
            for tc in tool_calls:
                fn = tc.function
                # Qualified name format: "<server_name>__<tool_name>"
                qualified = fn.name
                if "__" in qualified:
                    server_name, tool_name = qualified.split("__", 1)
                else:
                    server_name, tool_name = qualified, qualified
                try:
                    raw_args: Any = json.loads(fn.arguments) if fn.arguments else {}
                    tool_args: dict[str, Any] = cast(dict[str, Any], raw_args) if isinstance(raw_args, dict) else {}
                    tool_result = await self._mcp_registry.call_tool(
                        server_name, tool_name, tool_args
                    )
                    if mcp_servers_used is not None and server_name not in mcp_servers_used:
                        mcp_servers_used.append(server_name)
                    logger.info(
                        "Pipeline MCP tool called [server=%s tool=%s job_id=%s]",
                        server_name, tool_name, job_id,
                    )
                except Exception as exc:
                    tool_result = f"Tool call failed: {exc}"
                    logger.warning(
                        "Pipeline MCP tool call failed [server=%s tool=%s error=%s]",
                        server_name, tool_name, exc,
                    )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": tool_result,
                    }
                )

        logger.error("Tool-calling loop exhausted max rounds [max_rounds=%d]", max_rounds)
        raise ValueError(f"Pipeline LLM tool-calling loop exceeded {max_rounds} rounds")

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
