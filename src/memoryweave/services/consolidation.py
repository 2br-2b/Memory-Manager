"""
Tag consolidation service.

Implements merge, split, and prune logic for the tag tree.
Triggered manually via POST /api/v1/admin/consolidate or on a nightly schedule.

Pipeline:
  1. Merge — find leaf tag pairs that might be duplicates; LLM confirms; merge confirmed pairs.
  2. Split — find tags with too many memories; LLM proposes child tags; create them.
  3. Prune — delete deprecated leaf tags that have zero memories and no active children.
"""
from __future__ import annotations

import logging
from typing import Any, cast

from memoryweave.config import ConsolidationSettings
from memoryweave.llm.base import LLMProvider
from memoryweave.models import TagNode
from memoryweave.processing.prompts import (
    TAG_MERGE_SYSTEM,
    TAG_MERGE_USER,
    TAG_SPLIT_USER,
)
from memoryweave.storage.postgres import PostgresStore
from memoryweave.storage.tag_cache import TagCache

logger = logging.getLogger(__name__)

# How many sample memories to show the LLM when deciding on a split.
SPLIT_SAMPLE_SIZE = 8
# Maximum merge-pair evaluations per run (limits LLM calls).
MAX_MERGE_PAIRS = 20


class ConsolidationService:
    def __init__(
        self,
        postgres: PostgresStore,
        llm: LLMProvider,
        tag_cache: TagCache,
        settings: ConsolidationSettings | None = None,
    ) -> None:
        self.postgres = postgres
        self.llm = llm
        self.tag_cache = tag_cache
        self.settings = settings or ConsolidationSettings()

    async def run(self, triggered_by: str = "manual") -> dict[str, Any]:
        """Run the full consolidation pipeline and return a summary dict."""
        run_id = await self.postgres.start_consolidation_run(triggered_by)
        try:
            result = await self._do_consolidation()
            await self.postgres.finish_consolidation_run(run_id, result)
            return {"run_id": str(run_id), "status": "done", **result}
        except Exception as e:
            logger.error("Consolidation run failed [error=%s]", e)
            await self.postgres.fail_consolidation_run(run_id, str(e))
            raise

    # ─────────────────────────────────────────────────────────────
    # Internal orchestration
    # ─────────────────────────────────────────────────────────────

    async def _do_consolidation(self) -> dict[str, Any]:
        tree = await self.postgres.load_full_tag_tree()
        nodes = tree.nodes

        # Phase 1: merge similar leaf tags
        tags_merged = await self._merge_phase(nodes)
        if tags_merged:
            tree = await self.postgres.load_full_tag_tree()
            nodes = tree.nodes
            self.tag_cache.invalidate()

        # Phase 2: split overloaded tags
        tags_split = await self._split_phase(nodes)

        # Phase 3: prune deprecated empty leaf tags
        tags_pruned = await self.postgres.prune_deprecated_tags()

        if tags_split or tags_pruned:
            self.tag_cache.invalidate()

        logger.info(
            "Consolidation complete [merged=%d split=%d pruned=%d]",
            tags_merged, tags_split, tags_pruned,
        )
        return {
            "tags_merged": tags_merged,
            "tags_split": tags_split,
            "tags_deprecated": tags_pruned,
            "reflections_created": 0,
        }

    # ─────────────────────────────────────────────────────────────
    # Phase 1: merge
    # ─────────────────────────────────────────────────────────────

    async def _merge_phase(self, nodes: dict[str, TagNode]) -> int:
        """
        Find leaf tag pairs that may be duplicate concepts.
        Ask the LLM whether each candidate pair is truly the same.
        Merge confirmed pairs (fewer-memory tag into canonical).
        """
        parent_paths = {
            n.parent_path for n in nodes.values() if n.parent_path
        }
        leaf_nodes = [
            n for path, n in nodes.items()
            if path not in parent_paths and not n.is_deprecated
        ]

        candidates: list[tuple[TagNode, TagNode]] = []
        for i, a in enumerate(leaf_nodes):
            for b in leaf_nodes[i + 1:]:
                if len(candidates) >= MAX_MERGE_PAIRS:
                    break
                if a.parent_path == b.parent_path or _labels_overlap(a.label, b.label):
                    candidates.append((a, b))
            if len(candidates) >= MAX_MERGE_PAIRS:
                break

        merged = 0
        for node_a, node_b in candidates:
            try:
                raw: Any = await self.llm.complete_json(
                    system=TAG_MERGE_SYSTEM,
                    user=TAG_MERGE_USER.format(
                        path_a=node_a.path,
                        desc_a=node_a.description or node_a.label,
                        count_a=node_a.memory_count,
                        path_b=node_b.path,
                        desc_b=node_b.description or node_b.label,
                        count_b=node_b.memory_count,
                    ),
                    max_tokens=100,
                )
                if not isinstance(raw, dict):
                    continue
                result: dict[str, Any] = cast(dict[str, Any], raw)
                if not result.get("same"):
                    continue

                # Determine which path is canonical (LLM decides; fall back to higher-count)
                canonical = str(result.get("canonical", ""))
                if canonical not in (node_a.path, node_b.path):
                    canonical = node_a.path if node_a.memory_count >= node_b.memory_count else node_b.path
                deprecated = node_b.path if canonical == node_a.path else node_a.path

                count = await self.postgres.merge_tag(deprecated, canonical)
                logger.info(
                    "Tags merged [deprecated=%s canonical=%s memories_reassigned=%d]",
                    deprecated, canonical, count,
                )
                merged += 1
            except Exception as e:
                logger.warning(
                    "Merge check failed [a=%s b=%s error=%s]",
                    node_a.path, node_b.path, e,
                )

        return merged

    # ─────────────────────────────────────────────────────────────
    # Phase 2: split
    # ─────────────────────────────────────────────────────────────

    async def _split_phase(self, nodes: dict[str, TagNode]) -> int:
        """
        Find tags whose memory_count exceeds the split threshold.
        Ask the LLM if the tag represents multiple distinct concepts.
        If yes, create the proposed child tags under the existing tag.
        (Memory reassignment to children happens via future tagging passes.)
        """
        overloaded = [
            n for n in nodes.values()
            if not n.is_deprecated and n.memory_count >= self.settings.split_threshold
        ]

        splits_created = 0
        for node in overloaded:
            try:
                memories = await self.postgres.sample_memories_by_tag(
                    node.path, limit=SPLIT_SAMPLE_SIZE
                )
                if len(memories) < 3:
                    continue

                samples = "\n".join(
                    f"{i}. {m.content[:150]}"
                    for i, m in enumerate(memories)
                )
                raw: Any = await self.llm.complete_json(
                    system="You are reviewing a memory tag taxonomy. Return JSON only.",
                    user=TAG_SPLIT_USER.format(
                        path=node.path,
                        count=node.memory_count,
                        samples=samples,
                    ),
                    max_tokens=400,
                )
                if not isinstance(raw, dict):
                    continue
                result: dict[str, Any] = cast(dict[str, Any], raw)
                if not result.get("should_split"):
                    continue

                children_raw: Any = result.get("children", [])
                if not isinstance(children_raw, list):
                    continue

                for child_def in cast(list[Any], children_raw):
                    if not isinstance(child_def, dict):
                        continue
                    child_def_typed = cast(dict[str, Any], child_def)
                    child_path = str(child_def_typed.get("path", ""))
                    child_desc = str(child_def_typed.get("description", ""))
                    if not child_path or not child_path.startswith(node.path + "."):
                        continue
                    if len(child_path.split(".")) > 5:
                        continue
                    await self.postgres.create_tag(child_path, child_desc, node.path)
                    logger.info(
                        "Split: child tag created [parent=%s child=%s]",
                        node.path, child_path,
                    )
                    splits_created += 1

            except Exception as e:
                logger.warning("Split check failed [tag=%s error=%s]", node.path, e)

        return splits_created


# ─────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────

def _labels_overlap(label_a: str, label_b: str) -> bool:
    """Return True if two tag labels share at least one meaningful word."""
    words_a = {w for w in label_a.replace("-", " ").split() if len(w) > 2}
    words_b = {w for w in label_b.replace("-", " ").split() if len(w) > 2}
    return bool(words_a & words_b)
