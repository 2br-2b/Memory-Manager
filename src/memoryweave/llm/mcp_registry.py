"""
Pipeline MCP Registry.

Manages stdio MCP server subprocesses that the pipeline LLM can call during
its own AI procedures (extraction, tagging, contradiction detection, reflection).

Each configured server is launched at startup and kept alive for the process
lifetime. The registry routes tool calls to the correct server and returns
results as strings.
"""
from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import Tool as MCPTool

from memoryweave.config import PipelineMCPServerConfig, PipelineMCPSettings

logger = logging.getLogger(__name__)


@dataclass
class ToolDefinition:
    """Thin wrapper over MCP tool metadata used inside the pipeline."""
    server_name: str
    name: str
    description: str
    input_schema: dict[str, Any]

    def to_litellm_tool(self) -> dict[str, Any]:
        """Convert to the OpenAI-compatible tool format used by LiteLLM."""
        return {
            "type": "function",
            "function": {
                "name": f"{self.server_name}__{self.name}",
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


@dataclass
class _ServerState:
    config: PipelineMCPServerConfig
    session: ClientSession
    tools: list[MCPTool] = field(default_factory=lambda: [])


class PipelineMCPRegistry:
    """
    Manages connections to configured pipeline MCP servers.

    Each server is launched as a subprocess (stdio transport) at startup and
    kept alive for the process lifetime. Connections are torn down in
    ``shutdown()``.
    """

    def __init__(self, settings: PipelineMCPSettings) -> None:
        self._settings = settings
        self._servers: dict[str, _ServerState] = {}
        self._exit_stack = AsyncExitStack()
        self._started = False

    async def start(self) -> None:
        """Launch all configured MCP server subprocesses."""
        if self._started:
            return
        await self._exit_stack.__aenter__()
        for cfg in self._settings.tools:
            try:
                await self._connect(cfg)
            except Exception as exc:
                logger.warning(
                    "Failed to connect to pipeline MCP server [name=%s error=%s]",
                    cfg.name, exc,
                )
        self._started = True
        logger.info(
            "PipelineMCPRegistry started [servers=%s]",
            list(self._servers),
        )

    async def shutdown(self) -> None:
        """Close all MCP server connections."""
        if not self._started:
            return
        await self._exit_stack.__aexit__(None, None, None)
        self._servers.clear()
        self._started = False

    async def _connect(self, cfg: PipelineMCPServerConfig) -> None:
        params = StdioServerParameters(
            command=cfg.command,
            args=cfg.args,
            env=cfg.env or None,
        )
        read, write = await self._exit_stack.enter_async_context(
            stdio_client(params)
        )
        session = await self._exit_stack.enter_async_context(
            ClientSession(read, write)
        )
        await session.initialize()

        list_result = await session.list_tools()
        tools = list_result.tools if list_result else []

        self._servers[cfg.name] = _ServerState(config=cfg, session=session, tools=tools)
        logger.info(
            "Connected to pipeline MCP server [name=%s tools=%s]",
            cfg.name, [t.name for t in tools],
        )

    # ─────────────────────────────────────────────────────────
    # Public API
    # ─────────────────────────────────────────────────────────

    def tools_for_stage(self, stage: str) -> list[ToolDefinition]:
        """Return all tool definitions available for the given pipeline stage."""
        result: list[ToolDefinition] = []
        for state in self._servers.values():
            if stage not in state.config.available_in_stages:
                continue
            for tool in state.tools:
                result.append(
                    ToolDefinition(
                        server_name=state.config.name,
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=dict(tool.inputSchema) if tool.inputSchema else {},
                    )
                )
        return result

    async def call_tool(
        self, server_name: str, tool_name: str, args: dict[str, Any]
    ) -> str:
        """Call a tool on a registered pipeline MCP server.

        Returns the result as a plain string (content is joined if multiple
        parts are returned). Raises ``KeyError`` if the server is not found.
        """
        state = self._servers.get(server_name)
        if state is None:
            raise KeyError(f"Pipeline MCP server not found: {server_name!r}")

        result = await state.session.call_tool(tool_name, args)
        parts: list[str] = []
        for item in result.content:
            text: str | None = getattr(item, "text", None)
            if text is not None:
                parts.append(text)
        return "\n".join(parts)

    def health_status(self) -> dict[str, bool]:
        """Return reachability status for each configured server."""
        configured = {cfg.name for cfg in self._settings.tools}
        return {name: name in self._servers for name in configured}
