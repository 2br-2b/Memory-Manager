"""
In-process tag cache.
- Per-process TTL dict (no Redis needed)
- Invalidated via Postgres LISTEN/NOTIFY on 'tag_tree_updated'
- Fallback: expires after TTL regardless (handles missed NOTIFYs)
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone, timedelta
from typing import Any, Optional

from memoryweave.models import TagTree

logger = logging.getLogger(__name__)

# Loader signature: async () -> TagTree
_LoaderType = Callable[[], Coroutine[Any, Any, TagTree]]


class TagCache:
    def __init__(self, ttl_seconds: int = 60):
        self._tree: Optional[TagTree] = None
        self._loaded_at: Optional[datetime] = None
        self._ttl = timedelta(seconds=ttl_seconds)
        self._lock = asyncio.Lock()
        self._loader: Optional[_LoaderType] = None

    def set_loader(self, loader: _LoaderType) -> None:
        """Set the async function to call when cache needs refreshing."""
        self._loader = loader

    async def get_tree(self) -> Optional[TagTree]:
        async with self._lock:
            if self._is_stale():
                if self._loader:
                    self._tree = await self._loader()
                    self._loaded_at = datetime.now(timezone.utc)
                    logger.debug("Tag cache refreshed")
        return self._tree

    async def get_nodes_dict(self) -> dict[str, Any]:
        tree = await self.get_tree()
        if tree is None:
            return {}
        # Return as plain dicts for prompt formatting and API responses
        return {path: node.model_dump() if hasattr(node, 'model_dump') else dict(node)
                for path, node in tree.nodes.items()}

    def invalidate(self) -> None:
        self._tree = None
        self._loaded_at = None
        logger.debug("Tag cache invalidated")

    def _is_stale(self) -> bool:
        if self._tree is None:
            return True
        if self._loaded_at is None:
            return True
        return datetime.now(timezone.utc) - self._loaded_at > self._ttl
