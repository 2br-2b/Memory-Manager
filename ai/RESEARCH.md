# LLM Agent Memory Systems: Research Synthesis and Best Practices

*Compiled from deep research conducted March 2026. Covers literature through early 2026.*

---

## Overview

This document consolidates findings from two research reports produced during the MemoryWeave design process. The reports synthesized academic papers, production system analyses, and benchmark data on LLM agent memory systems. The core finding that runs through all of the research: **retrieval method is the dominant factor in memory system performance — not write strategy, not storage format**. The "Diagnosing" paper (see below) demonstrated a 20-point accuracy swing across retrieval methods versus only 3–8 points across write strategies, with retrieval precision correlating r=0.98 with downstream task accuracy.

---

## Key Papers and Sources

### Foundational

**Generative Agents: Interactive Simulacra of Human Behavior**
Park et al., Stanford — UIST 2023
[https://arxiv.org/abs/2304.03442](https://arxiv.org/abs/2304.03442)

The foundational paper for agent memory. Introduced the three-factor scoring model combining recency, importance, and relevance. Established exponential recency decay (`recency = 0.995^hours_since_last_access`), LLM-assigned importance scores (1–10 scale), and the reflection mechanism (triggered when cumulative importance > 150). Decay is based on *last access time*, not creation time — frequently retrieved memories remain highly scored. This paper's formula remains the standard reference for temporal weighting.

---

**A Survey on the Memory Mechanism of Large Language Model based Agents**
Zhang et al., 2024 — ACM Transactions on Information Systems
[https://arxiv.org/abs/2404.13501](https://arxiv.org/abs/2404.13501)

The first comprehensive academic survey of agent memory. Provides the categorical framework used by subsequent research: memory by source (sensory, short-term, long-term), by storage form (in-context, external, in-weights, in-cache), and by operation (reading, writing, management). Essential reference for vocabulary and framing.

---

### High-Performance Memory Architectures

**A-MEM: Agentic Memory for LLM Agents**
Xu et al. — arXiv:2502.12110 (accepted NeurIPS 2025)
[https://arxiv.org/abs/2502.12110](https://arxiv.org/abs/2502.12110)

The closest academic precedent to the MemoryWeave architecture. Uses a Zettelkasten-inspired system where each memory note carries: original content, LLM-generated contextual description, keywords, tags, a dense embedding vector, and dynamic links to related notes. The key innovation is **memory evolution** — when new memories arrive they can trigger updates to tags, descriptions, and links of *existing* memories, so early memories get richer annotations over time.

Key results:
- Doubles performance on complex multi-hop reasoning vs. baselines
- ~1,200 tokens per operation
- Processing time: 5.4s (GPT-4o-mini), 1.1s (Llama 3.2 1B)
- 12× slower construction than SimpleMem but richest organization

A-MEM's success stems from combining tags, keywords, and embeddings per note — not any single retrieval modality alone.

---

**SimpleMem: Simple and Efficient Agentic Memory**
2026 — arXiv (early 2026)
[https://tekta.ai/simplmem-analysis](https://tekta.ai/simplmem-analysis) *(analysis; arxiv link pending at time of research)*

The most token-efficient system studied. Achieves the highest F1 score on LoCoMo (43.24) at the lowest token cost (531 tokens/query) — better than Mem0 (34.20 F1 at 973 tokens) and far better than full-context approaches (~16,900 tokens).

Three core mechanisms:

1. **Entropy-aware ingestion filtering**: Sliding window of 10 messages scored via `H(W_t) = α·EntityNovelty(W_t) + (1-α)·SemanticNovelty(W_t)`. Windows scoring below τ=0.35 are discarded without any LLM call. Eliminates up to 50% of conversation tokens (phatic chatter, redundant confirmations) at zero LLM cost.

2. **Recursive consolidation**: Background process inspired by biological sleep consolidation. Clusters related memories by affinity and generates abstractions, preserving originals.

3. **Adaptive query-aware retrieval**: Retrieval strategy adjusts based on query characteristics rather than using static weights.

Construction time: 92.6 seconds vs. A-MEM's 5,140 seconds. Enables 1.5B parameter models to match GPT-4o on memory benchmark tasks.

---

**Diagnosing Retrieval vs. Utilization Bottlenecks in LLM Agent Memory**
2026 — arXiv:2603.02473
[https://arxiv.org/abs/2603.02473](https://arxiv.org/abs/2603.02473)

The most operationally relevant paper in the set. Directly measures the contribution of retrieval method, write strategy, and utilization to overall accuracy. Key findings:

- **Retrieval dominates**: 20-point accuracy swing across retrieval methods vs. 3–8 points from write strategy
- Retrieval precision correlates r=0.98 with downstream accuracy
- **Raw chunks + hybrid retrieval (77–81% accuracy) outperforms extracted facts + cosine-only (72%)**
- Extracted Facts + BM25 is the *worst* combination tested: 49.4% accuracy (>50% failure rate)
- Keyword/BM25 retrieval with extracted facts: **46.3% retrieval failure rate** under vocabulary mismatch
- Hybrid (BM25 + dense vector + reranking) cuts failures from 35.3% to 11.4%

The implication: optimize retrieval first. Preserve original context — tags and vectors should augment, not replace, the original text.

---

**Memory-R1: Enhancing Large Language Model Agents to Manage and Utilize Memories via Reinforcement Learning**
2025 — arXiv
[https://arxiv.org/abs/2502.12110](https://arxiv.org/abs/2502.12110) *(distinct from A-MEM)*

Validates the pre-response memory selection pattern through RL-trained memory management. Rather than using prompt engineering for ADD/UPDATE/DELETE/NOOP decisions, trains the decision policy via RL with only 152 training QA pairs.

Results: **+48% F1, +69% BLEU-1** over Mem0 on LoCoMo. Suggests that even minimal task-specific fine-tuning on memory operations substantially outperforms prompt-based approaches. Also implements the pre-filtering agent pattern: an RL-trained Answer Agent distills 60 retrieved candidates down to the most relevant subset before the main agent responds.

---

**Mem0: Building Production-Ready AI Agents with Scalable Long-Term Memory**
Chhikara et al., 2025 — arXiv:2504.19413
[https://arxiv.org/abs/2504.19413](https://arxiv.org/abs/2504.19413)

Two-phase extraction pipeline: LLM identifies candidate facts (ADD/UPDATE/DELETE/NOOP per fact vs. top-K similar existing memories). On LOCOMO benchmark: 26% higher accuracy than OpenAI's memory, 90% token savings versus full-context.

Known failure modes (from production use, not the paper):
- Lossy extraction discards original conversational context permanently
- Deduplication bug: adding the same memory twice can delete the original (GitHub #1674)
- Benchmark scores (LOCOMO) not reproducible — actual LLM scores reported ~0.20 vs. claimed figures
- Extracted Facts + BM25 achieves only 49.4% accuracy (per Diagnosing paper)

---

**Zep: A Temporal Knowledge Graph Architecture for Agent Memory**
Rasmussen, P. — Zep/Graphiti technical report, 2025
[https://blog.getzep.com/content/files/2025/01/ZEP__USING_KNOWLEDGE_GRAPHS_TO_POWER_LLM_AGENT_MEMORY_2025011700.pdf](https://blog.getzep.com/content/files/2025/01/ZEP__USING_KNOWLEDGE_GRAPHS_TO_POWER_LLM_AGENT_MEMORY_2025011700.pdf)

The most sophisticated memory architecture studied. Builds a **temporal knowledge graph** (via Graphiti/Neo4j) with entity and relationship extraction. Implements a full bi-temporal model (see Temporal section). Scored 94.8% on DMR benchmark and 18.5% accuracy improvement on LongMemEval.

Known failure modes (from Graphiti GitHub issues):
- Graph construction fails when LLM output exceeds 8,192 tokens (#760)
- Duplicate entities with non-default Neo4j DB names (#875)
- First-time edges lose custom attributes (#1111)
- Event-loop conflicts with async frameworks — requires FastAPI wrapper for stability

---

**MemGPT: Towards LLMs as Operating Systems**
Packer et al., UC Berkeley, 2023 — arXiv:2310.08560
[https://arxiv.org/abs/2310.08560](https://arxiv.org/abs/2310.08560)

*(Now productized as Letta)*

Agent-managed two-tier memory: core memory (always in context, like RAM) and archival memory (vector-indexed long-term, like disk). Agent controls memory via function calls. Scored 93.4% on DMR but consumes ~16,900 tokens per operation.

Known failure modes:
- Context window exhaustion loop: summarization process can exceed context limit during overflow (#957)
- `request_heartbeat` causes infinite tool-call loops
- Heartbeats deprecated in Letta V1 rewrite due to these architectural flaws

---

**RAPTOR: Recursive Abstractive Processing for Tree-Organized Retrieval**
Sarthi et al., Stanford — ICLR 2024
[https://arxiv.org/abs/2401.18059](https://arxiv.org/abs/2401.18059)

Establishes the tree-based hierarchical retrieval approach that informs the MemoryWeave consolidation job design. Clusters embeddings at multiple granularities using HDBSCAN, generates LLM summaries per cluster, and builds a tree structure enabling multi-granularity retrieval (query both summary and detail nodes). Background consolidation in MemoryWeave follows this pattern.

---

**Blended RAG: Improving RAG Accuracy with Semantic Search and Hybrid Query-Based Retrievers**
IBM Research, 2024
[https://arxiv.org/abs/2404.07220](https://arxiv.org/abs/2404.07220)

Concludes that three-way retrieval (BM25 + dense vectors + sparse vectors) is optimal, outperforming all two-way combinations. Hybrid search improves recall by **15–30%** over any single method. The basis for MemoryWeave's hybrid retrieval pipeline.

---

## Core Best Practices

### 1. Retrieval Design (Highest Impact)

**Use three-stage hybrid retrieval:**

- **Stage 1 — Parallel recall (10–25ms):** Dense vector HNSW search (top-20) + sparse BM25/SPLADE search (top-20), fused via Reciprocal Rank Fusion (k=60). RRF is score-scale agnostic — uses only rank positions, requires no tuning, and is ideal for combining heterogeneous retrieval signals.
- **Stage 2 — Precision reranking (50–200ms):** Cross-encoder reranking of top-20 to top-5. The model `cross-encoder/ms-marco-MiniLM-L-6-v2` is the standard lightweight choice. Cross-encoders consistently match or outperform LLM-based rerankers at far lower latency. (ZeroEntropy benchmark: ~0.78 NDCG@10 vs. GPT-5-mini at 0.70.)
- **Stage 3 — LLM reasoning (500–2000ms, optional):** Only for complex multi-hop queries. Avoid in the hot path.

**Latency comparison:**
| Method | Latency |
|---|---|
| Pure vector ANN | 2–15ms |
| Hybrid + RRF | 10–25ms |
| + Cross-encoder reranking | 60–225ms |
| LLM-based tag selection | 500–2000ms |

LLM-based tag selection is 50–200× slower than vector search. Use structured payload filters (sub-millisecond) for tag-based pre-filtering rather than LLM calls.

**Preserve original context.** Raw chunks + hybrid retrieval (77–81% accuracy) outperforms Mem0-style extraction + cosine retrieval (72%). The Diagnosing paper's most striking finding: expensive extraction can hurt more than it helps.

---

### 2. Temporal Memory

**Implement bi-temporal records** (from Zep/Graphiti):
- `t_valid_start` / `t_valid_end`: when the fact was true in the world
- `t_system_created` / `t_system_invalidated`: when the system learned/invalidated the fact

**Never delete — invalidate.** When "I moved to Boston" contradicts "I live in New York," set `t_valid_end` on the old fact rather than deleting it. This preserves provenance and enables point-in-time queries.

**Use exponential recency decay** (from Generative Agents):
```
recency = decay_factor ^ hours_since_last_access
```
- The paper uses `decay_factor = 0.995` per hour (game simulation, fast decay)
- For a personal assistant, `decay_factor = 0.999` per hour gives ~29 day half-life
- Decay is on *last access time*, not creation time — retrieved memories stay fresh

**Three-factor retrieval score** (Generative Agents):
```
score = α_recency · recency + α_importance · importance + α_relevance · relevance
```
All three normalized to [0,1], equal weights in the original paper.

**Importance scoring:** LLM assigns 1–10 at creation time. Anchored scale: 1 = "brushing teeth, making bed"; 10 = "a break up, college acceptance." Reflections trigger when cumulative importance of recent memories exceeds 150.

**Implement both episodic and semantic memory.** Episodic: timestamped raw conversation chunks. Semantic: extracted facts, preferences, beliefs. Background consolidation connects them (hippocampal → neocortical transfer analogy). Systems implementing both consistently outperform single-type systems.

---

### 3. Write Strategy

**Filter at ingestion before any LLM call** (SimpleMem):
- Score each conversation window: `H(W_t) = α·EntityNovelty + (1-α)·SemanticNovelty`
- Discard windows scoring below τ=0.35 (phatic chatter, redundant confirmations)
- Eliminates ~30–50% of tokens with zero LLM cost

**Atomic decomposition at extraction:**
- Coreference resolution: "He" → the person's name
- Temporal anchoring: "next Friday" → ISO-8601 date
- Extract self-contained statements (true without surrounding context)

**Control tag vocabulary** to prevent vocabulary mismatch at retrieval. The 46% retrieval failure rate under vocabulary mismatch (Diagnosing paper) is the central risk of pure tag systems. Maintain a canonical ontology the LLM selects from, supplemented by free-form tags periodically reconciled during consolidation.

**Triple-index every memory:** dense embedding + sparse BM25 features + structured metadata (tags, timestamps, user ID). Store all three at write time; use all three at retrieval time.

**Separate ingestion from consolidation latency tiers:**
- Ingestion (per conversation turn): cheap and fast — entropy filter, basic extraction, embedding
- Consolidation (nightly background): expensive and thorough — clustering, abstraction generation, tag reconciliation, reflection generation

---

### 4. Background Consolidation

**Affinity-based clustering** (SimpleMem):
```
ω_ij = β·cos(v_i, v_j) + λ·exp(-γ·|t_i - t_j|)
```
Combines semantic similarity and temporal proximity. Cluster threshold ~0.85. Memories within a cluster are merged into abstractions while originals are archived.

**Generate reflections at importance threshold** (Generative Agents): When cumulative importance of recent events exceeds 150, generate 3 high-level questions from the most recent memories, extract insights with cited evidence, store as reflection-type memories with provenance links.

**RAPTOR-style hierarchical tree:** Cluster detail-level embeddings via HDBSCAN, generate LLM summaries per cluster, build a multi-granularity retrieval tree. Enables querying at different levels of abstraction.

**Tag ontology maintenance during consolidation:**
- Merge near-duplicate tags (embedding similarity > 0.92)
- Split overloaded tags when a leaf has too many memories and clear sub-clusters form
- Reconcile free-form tags into the controlled vocabulary
- Deprecate empty tags — never delete (maintain provenance)

---

### 5. Token Costs (Benchmarks)

| System | Tokens/query | F1 (LoCoMo) |
|---|---|---|
| Full context / Letta | ~16,900 | — |
| A-MEM | ~1,200 | — |
| Mem0 | ~973 | 34.20 |
| **SimpleMem** | **~531** | **43.24** |

Embedding costs: OpenAI text-embedding-3-small at $0.02/million tokens. Self-hosted SentenceTransformers: ~9,000 tokens/second on a g4dn.4xlarge ($1.20/hr). For 2 million embeddings (1,000 users × 100 conversations × 20 turns), self-hosted FAISS costs ~$16/year vs. ~$2,400/year on Pinecone.

---

### 6. Vector Database Selection

For self-hosted Kubernetes deployment at 10K–100K memories:

**Qdrant (recommended):**
- 100K memories at 1536 dimensions: ~880MB RAM
- Native hybrid search via prefetch + server-side RRF in one HTTP call
- Filterable HNSW with <10% latency overhead for metadata filtering
- Official Helm chart for Kubernetes
- Single pod: 1–2 CPU, 1.5GB RAM, 10GB SSD

**PGVector (if minimizing services):**
- Zero additional services if Postgres already exists
- Hybrid search via SQL (manual RRF combining vector cosine + tsvector)
- HNSW at 100K vectors: ~5–10ms
- Tradeoff: vector indexes compete with Postgres for RAM; no native hybrid API

**Avoid Chroma for production:** HNSW must fit entirely in RAM (no mmap), single-node only, no native OSS hybrid search, linear performance degradation.

**Avoid Weaviate at small scale:** Best-in-class native hybrid search (BM25F + vector with configurable fusion) but 2–4× Qdrant's RAM footprint.

---

### 7. Common Failure Modes to Design Around

**Mem0 / extraction-based systems:**
- Lossy extraction discards original context permanently — unrecoverable
- Vocabulary mismatch between extracted facts and retrieval queries (49.4% accuracy in worst case)
- Deduplication can delete originals rather than performing no-ops
- Published benchmarks not reproducible in practice

**Zep / graph-based systems:**
- Graph construction fails when LLM output exceeds context limits
- Duplicate entities from non-default configurations
- Event-loop conflicts require process isolation wrappers
- High operational complexity

**Letta / agent-managed memory:**
- Context window exhaustion during overflow creates irresolvable loops
- Unbounded tool-call chaining without user response
- Core memory blocks permanently consume context window headroom

**Pure tag-based retrieval:**
- 46.3% retrieval failure rate under vocabulary mismatch (BM25 + extracted facts)
- Tag drift: inconsistent tagging of similar content over time
- Tag explosion: unbounded tag space growth without consolidation
- Non-determinism: same content tagged differently across sessions

**N8n native memory nodes:**
- Simple Memory: ignores Context Window Length limit (returns all history — 100–200K tokens after 15 minutes)
- Postgres Chat Memory: full table returned instead of windowed context (GitHub #12958)
- Redis Chat Memory: new connection per execution → pool exhaustion under load
- No native entity, summary, semantic, tag-based, or hierarchical memory

---

### 8. Design Principles (Summary)

1. **Retrieval first.** With a 20-point accuracy swing from retrieval method vs. 3–8 points from write strategy, a better retrieval pipeline delivers more value than any write-side sophistication.

2. **Preserve original context.** Tags and vectors augment; they don't replace. The original text is irreplaceable after extraction discards it.

3. **Control tag vocabulary.** Vocabulary mismatch is the central failure mode of tag-based systems. A canonical ontology with LLM selection (not free-form generation) bridges the write-read gap.

4. **Invalidate, never delete.** Bi-temporal records with validity intervals enable point-in-time queries, preserve provenance, and prevent the data loss that plagues deletion-based systems.

5. **Separate latency tiers.** Pre-response retrieval: <300ms (vector search + filter + rerank). Post-response write: seconds (LLM extraction + embedding + upsert). Background consolidation: minutes (clustering + abstraction + reconciliation). Each tier has different latency tolerances and should be designed independently.

6. **LLM calls belong off the hot path.** Vector ANN at 2–15ms vs. LLM tag selection at 500–2000ms. Use payload filters for tag pre-filtering at retrieval time; use LLMs for extraction, tagging, and consolidation off the hot path.

---

## Benchmark Reference

**DMR (Dialog Memory Retrieval):** Measures whether a system can retrieve the correct memory given a query. Zep: 94.8%, Letta: 93.4%.

**LoCoMo:** Long-term conversation memory benchmark. SimpleMem: 43.24 F1 / 531 tokens. Mem0: 34.20 F1 / 973 tokens.

**LongMemEval:** Evaluates long-context memory across extended conversation histories. Zep/Graphiti: +18.5% accuracy improvement over baseline.

**LOCOMO:** Mem0's primary benchmark. Mem0: +26% accuracy vs. OpenAI memory, 90% token savings vs. full-context. (Note: community-reported actual scores substantially lower than paper figures.)

---

*These findings were used to design MemoryWeave's hybrid retrieval pipeline (dense + sparse + RRF + cross-encoder + MMR), bi-temporal data model, entropy-based ingestion filtering, tag vocabulary system, and nightly consolidation job.*