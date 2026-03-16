# LLM agent memory systems: an architectural deep dive

**Retrieval quality — not storage sophistication — is the dominant factor in agent memory performance.** This finding, replicated across multiple independent studies in 2025–2026, upends the conventional focus on ever-more-complex write pipelines. The "Diagnosing Retrieval vs Utilization Bottlenecks" paper (Yuan et al., March 2026) demonstrates a **20-percentage-point accuracy spread** across retrieval methods but only 3–8 points across write strategies on LoCoMo. Raw chunked storage with zero LLM calls matches or outperforms expensive extraction pipelines when paired with hybrid reranking. IBM's Blended RAG confirms this: three-way hybrid retrieval (BM25 + dense + sparse) consistently outperforms any single method or two-way combination. For anyone designing a memory system like MemoryWeave, the implication is clear — invest in retrieval before write-time processing.

This report covers every major memory system architecture available as of early 2026, organized by depth of analysis. Each system is evaluated on storage model, write pipeline, retrieval pipeline, temporal handling, benchmarks, failure modes, LLM coupling, self-hostability, and unique innovations.

---

## OpenClaw: file-first memory with graceful degradation

OpenClaw (MIT-licensed, 315K+ GitHub stars) takes a radical position: **plain Markdown files are the sole source of truth**. The vector/keyword index is derivative — delete the SQLite database and it rebuilds from files. This makes memory human-readable, Git-friendly, and vendor lock-in-free.

**Storage model.** Three file types form the memory layer. `MEMORY.md` holds curated long-term facts and preferences, loaded into context at session start (private/DM sessions only). Daily logs in `memory/YYYY-MM-DD.md` are append-only journal entries — today and yesterday loaded automatically. Session transcripts in `sessions/` are indexed for search but never loaded directly. The SQLite index at `~/.openclaw/memory/<agentId>.sqlite` stores chunks with embeddings, an FTS5 virtual table for BM25, and optionally a `vec0` virtual table via sqlite-vec for vector acceleration. An `embedding_cache` table deduplicates embeddings across files using SHA-256 hashes.

**Write pipeline.** OpenClaw's write path is unusual: the **LLM agent itself decides what to write** using standard file-write tools. There is no automated extraction pipeline. The system's key innovation is the **pre-compaction memory flush** — when token usage approaches the context window limit (e.g., ~176K of 200K tokens), a silent agentic turn is triggered, prompting the LLM: "Session nearing compaction. Store durable memories now." This addresses the "compaction amnesia" problem where context window summarization destroys important facts. The flush is tracked per-compaction cycle and skipped in read-only mode.

**Retrieval pipeline.** The builtin backend runs hybrid search: vector candidates (top `maxResults × 4`) by cosine similarity and BM25 candidates (same count) via FTS5 are retrieved in parallel, then fused with **70% vector / 30% BM25 weighted merge**. BM25 scores are normalized as `1/(1 + max(0, rank))`. Optional MMR reranking (λ=0.7, Jaccard text similarity, off by default) adds diversity. Optional temporal decay uses exponential half-life: `score × e^(-λ × ageInDays)` with a **30-day half-life** by default, exempting evergreen files like `MEMORY.md`. If sqlite-vec fails, the system falls back to brute-force JS cosine similarity; if embeddings fail entirely, BM25-only search continues. The system never hard-fails.

**QMD backend (experimental).** An alternative backend shells out to Tobi Lütke's `qmd` CLI, which runs fully locally via Bun + node-llama-cpp with embeddinggemma-300M for embeddings and Qwen3 for reranking. QMD's full pipeline adds LLM query expansion (original + 2 variants), RRF fusion (k=60, original query 2× weight), top-rank bonuses, and a position-aware blend between RRF and LLM reranker scores. Full `query` mode takes ~8.2s versus ~0.14s for BM25-only `search` mode. As of March 2026, the QMD backend has documented systemic issues (GitHub #11308) — too slow on CPU-only VPS, permanent fallback after timeout, 5% embedding failures, collection name mismatches — and is not recommended for production.

**Embedding providers.** Auto-selection priority: local GGUF → OpenAI (`text-embedding-3-small`, 1536 dims) → Gemini → Voyage → Mistral → Ollama → disabled. Batch indexing via OpenAI/Gemini/Voyage reduces cost by 50%. Gemini embedding-2 enables multimodal memory indexing of images and audio files.

**Performance.** Search latency is reported at <100ms for 10K chunks (builtin hybrid). Index size runs ~5KB per 1K tokens with 1536-dim embeddings. No formal benchmarks exist — these figures come from community analysis of commit f99e3dd (January 2026).

**Failure modes.** No cross-agent memory sharing (isolated silos per agentId). No structured relationship graph — memories are flat files. Storage growth is unbounded with no built-in retention policies. Memory quality depends entirely on the LLM's judgment about what to save, creating a tight coupling between model capability and memory effectiveness. Despite the flush mechanism, information can still be lost during compaction if the LLM doesn't save it.

**Self-hostability.** Fully self-hosted single Node.js process on macOS/Linux/Windows(WSL2). Minimal requirements: 2 CPU cores, 4GB RAM, 20GB storage for API-based models. Can run on a Raspberry Pi. Data never leaves the user's machine beyond authorized LLM API calls.

**Unique innovations worth borrowing.** The pre-compaction flush is a genuinely novel idea — no other system proactively prompts the agent to persist context before summarization. The graceful degradation chain (sqlite-vec → JS cosine → BM25-only) is production-wise. The file-first philosophy means memory is debuggable with `cat` and versionable with `git`.

---

## Mem0: extract-then-update with triple hybrid storage

Mem0 (Apache 2.0, 29K+ stars, $24M Series A) takes the opposite approach from OpenClaw: it uses an **LLM extraction pipeline** to distill conversations into atomic facts, then reconciles each fact against existing memory through a second LLM call.

**Storage model.** Three backends operate in parallel. A **vector store** (default: Qdrant at `/tmp/qdrant`; 22+ providers supported including Pinecone, pgvector, Milvus, Elasticsearch) holds dense embeddings of extracted facts. A **graph store** (default: Neo4j; also Memgraph, AWS Neptune, Kuzu) maintains entity-relationship triplets. A **history/audit store** (SQLite or Postgres) logs every memory modification with `old_memory`, `new_memory`, event type, and timestamps via SQLAlchemy + Alembic migrations.

**Write pipeline (two phases).** Phase 1 — Extraction: the system assembles a prompt from three sources — a periodically refreshed async conversation summary, the last 10 messages, and the current message pair. One LLM call extracts a set of candidate facts Ω = {ω₁, ω₂, ..., ωₙ} as concise, atomic statements. Phase 2 — Update: for each candidate fact, the system retrieves the top 10 semantically similar existing memories from the vector store, then makes an LLM tool-call to decide ADD (new fact), UPDATE (augment existing), DELETE (contradiction), or NOOP. This means **1 + n LLM calls minimum** per `memory.add()`, where n is the number of extracted facts. With graph memory enabled (Mem0ᵍ), additional calls handle entity extraction, relationship establishment, conflict detection, and deletion detection — roughly 3–5 more LLM calls. Graph conflicts are **soft-deleted** (marked `invalid`) rather than hard-deleted, preserving temporal history.

**Retrieval pipeline.** Basic vector search requires zero LLM calls — query embedding against the vector store returns top-k results. Graph retrieval runs two concurrent strategies via ThreadPoolExecutor: entity-centric retrieval (LLM extracts entities from query → embedding similarity → Cypher queries → BM25 reranking via `rank_bm25.BM25Okapi`) and semantic triplet matching (query embedding matched against relationship triplets). When both stores are enabled, results are returned as separate `results` (vector) and `relations` (graph) fields. Optional reranking via `RerankerFactory` is available.

**Benchmarks and controversies.** On LoCoMo (GPT-4o-mini), Mem0 reports **66.9% J-score** (base) and **68.5%** (graph variant Mem0ᵍ), versus 52.9% for OpenAI Memory and 58.1% for LangMem. However, the **full-context baseline achieves ~72.9%**, meaning simply feeding the entire conversation to the LLM outperforms Mem0 on accuracy. Letta demonstrated a simple filesystem agent scoring **74.0%** on LoCoMo. Mem0's p95 latency is **1.44s** (base) / **2.59s** (graph) versus 16.5s for full-context. On MemoryBench (arXiv 2510.17281), Mem0 **could not process** long-input tasks in reasonable time and did not consistently outperform naive RAG baselines. MemoryAgentBench (2025) found Mem0 suffers from **severe information loss** due to fact compression.

**Failure modes.** The extraction LLM permanently loses details it doesn't deem "salient" — playlist names, specific numbers, game moves. Default Qdrant storage at `/tmp/qdrant` may not persist across restarts. Graph memory adds ~2% accuracy for roughly double the latency and token usage. Disputed benchmarking of competitors (Zep, MemGPT) has generated public controversy. Vertex AI default dimension mismatch (1536 vs 768) causes silent errors.

**OpenMemory MCP server.** Mem0's self-hosted variant runs as a Docker Compose stack: FastAPI backend (port 8765) + Qdrant + PostgreSQL + Next.js dashboard (port 3000). Requires an OpenAI API key. Exposes MCP tools (`add_memories`, `search_memory`, `list_memories`) compatible with Claude Desktop, Cursor, VS Code, and Windsurf. Per-app ACLs and audit logs are included. All data stays local.

**Self-hostability.** Fully self-hostable with `pip install mem0ai` (SQLite + Qdrant). Production deployments need explicit Qdrant and PostgreSQL configuration. Supports 16+ LLM providers via `LlmFactory`, including Ollama for fully local operation. Default LLM is `gpt-4.1-nano-2025-04-14`.

---

## Zep / Graphiti: temporal knowledge graphs with bi-temporal edges

Graphiti (Apache 2.0, 22.8K+ stars) is the open-source temporal knowledge graph engine powering Zep's commercial memory layer. Its defining innovation is a **bi-temporal edge model** that tracks both when facts are true in reality and when the system learned about them — enabling point-in-time queries on both timelines.

**Storage model.** The graph G = (N, E, ϕ) comprises three hierarchical subgraphs. The **Episode subgraph** stores raw input data as EpisodicNodes with content, timestamps, and chronological NEXT_EPISODE edges — this is the non-lossy ground truth. The **Semantic Entity subgraph** contains EntityNodes (people, places, concepts with 1024-dim embeddings) and EntityEdges (facts/relationships with bi-temporal timestamps). MENTIONS edges provide bidirectional provenance between episodes and derived facts. The **Community subgraph** clusters strongly connected entities via label propagation (not Leiden, chosen for dynamic extensibility) with LLM-generated summaries. A newer **SagaNode** type groups related episodes into narrative chains.

**Bi-temporal model (exact mechanics).** Every EntityEdge carries four timestamps across two timelines. Timeline T (event time): `valid_at` (when the fact became true in reality) and `invalid_at` (when superseded in reality, null if current). Timeline T' (transaction time): `created_at` (when ingested into the system) and `expired_at` (when the record was logically replaced). When "Alice works at Company Y" is ingested on March 1 with `valid_at` = February 15, the old "Alice works at Company X" edge gets `invalid_at` = February 15 and `expired_at` = March 1. This enables queries like "Where did Alice work on Feb 1?" (Company X via T) and "What did we know on Jan 15?" (Company X via T'). Old facts are invalidated, never deleted, preserving full history.

**Write pipeline.** Each episode processes through 7–8 steps. Entity extraction uses the current message plus the last 4 messages (2 turns) with a **reflection technique** inspired by Reflexion to minimize hallucinations. Entity resolution has been optimized with a deterministic front-end (v1.0+): Shannon entropy gating → MinHash/LSH with 3-gram shingles → Jaccard threshold >0.9 for deterministic matches → LRU caching, with LLM fallback only for ambiguous cases. Fact extraction produces (subject, predicate, object) triplets. Temporal extraction assigns all four timestamps using t_ref for relative dates. Contradiction detection compares new edges against existing ones, setting `invalid_at` on old edges. Community updates use single recursive label propagation steps. Total: **~6–10+ LLM calls per episode** (4–6 for node operations, 2–4 for edge operations).

**Retrieval pipeline.** Three concurrent search strategies execute with **zero LLM calls by default**: cosine semantic similarity (φ_cos) on 1024-dim edge/node embeddings, Okapi BM25 full-text search (φ_bm25) on name/summary fields via Neo4j's Lucene, and breadth-first graph traversal (φ_bfs) from seed nodes (including recent episodes for recency). Reranking options include RRF, MMR, episode-mentions frequency, node distance, and optional cross-encoder (the only option requiring an LLM call). P95 retrieval latency is **300ms** in production, scaling in near-constant time regardless of graph size.

**Benchmarks.** On DMR (the MemGPT benchmark), Zep scores **94.8%** with GPT-4-turbo and **98.2%** with GPT-4o-mini versus MemGPT's 93.4% — though Zep's own paper acknowledges DMR is too easy (60 messages fit in modern context windows). On LongMemEval, Zep reports **+15.2% accuracy improvement** over full-context baseline with GPT-4o-mini and **+18.5%** with GPT-4o, with ~90% latency reduction and ~2% of baseline token usage.

**Graph backends.** Neo4j 5.26+ is primary. FalkorDB (Redis protocol, up to **496x faster P99** per their benchmarks) is now the default for the MCP server. Kuzu provides embedded columnar storage. Amazon Neptune uses OpenSearch Serverless for full-text search.

**Failure modes.** The primary bottleneck is **LLM rate limits during ingestion** — even with SEMAPHORE_LIMIT=1, users hit 429 errors. Non-OpenAI/Gemini models frequently produce incorrect JSON schemas, causing ingestion failures. Community drift from label propagation requires periodic full refreshes. Episodes to a single graph must process sequentially; typical <10 seconds per episode, worst case several minutes. DEFAULT_MAX_TOKENS is hardcoded at 8192, often insufficient for complex operations.

**Self-hostability.** Graphiti is fully self-hostable: `pip install graphiti-core`, plus a graph database and LLM API key. Zep Community Edition is deprecated; open-source effort focuses exclusively on Graphiti. Zep Cloud offers managed deployment with SOC 2 Type II and HIPAA BAA, starting at $25/month.

---

## Letta / MemGPT: the agent manages its own memory

MemGPT (ICML, arXiv:2310.08560) introduced the foundational metaphor: treat LLM context windows like physical RAM, with external storage as disk, and let the agent manage its own memory through function calls. Letta is the commercial platform that evolved from the research paper.

**Storage model.** Two tiers mirror the OS virtual memory analogy. **Tier 1 (Main Context)** is subdivided into three contiguous sections: read-only system instructions (describing the control flow and function schemas), read-write **core memory blocks** (labeled text sections like "human" and "persona," each with a 2,000-character limit, always pinned to context), and a FIFO message queue (rolling history with a recursive summary in the first slot). **Tier 2 (External Context)** contains **recall storage** (complete, unabridged message history in PostgreSQL/pgvector, automatically logged) and **archival storage** (vector database table storing arbitrary text with embeddings, infinite capacity, HNSW-indexed). An "A/R Stats" section in the context window tells the agent how many items exist in archival and recall storage.

**Write pipeline.** The agent decides what to store using memory management tools: `memory_insert`, `memory_replace`, `memory_rethink` (rewrite entire block), and `archival_memory_insert` for long-term storage with auto-computed embeddings. The decision process is **entirely self-directed** — the LLM evaluates information importance using "cognitive triage" with no external scoring function. When core memory blocks are full, the agent moves existing content to archival and stores new important info in core. Memory pressure warnings fire at ~70% context window utilization, giving the agent a chance to save before eviction.

**Context window management.** The Queue Manager handles the FIFO buffer: new messages append, a warning threshold (~70%) inserts a system message, and a flush threshold (100%) evicts a configurable portion (e.g., 50%). Evicted messages are **recursively summarized** — the summary replaces the first queue slot, creating a lossy compression where older messages progressively lose detail. All evicted messages remain permanently searchable in recall storage. With GPT-4o-mini (32K context), approximately **6.5% of the context** (2,093 tokens) is consumed by system prompt and tooling before any conversation begins.

**Retrieval pipeline.** Three search modalities: embedding-based cosine similarity via pgvector HNSW for archival memory (`archival_memory_search` with pagination), text-based search over conversation history (`conversation_search`), and date-range search (`conversation_search_date`). Multi-hop retrieval is supported through **function chaining**: the agent calls search, examines results, then triggers another search via `request_heartbeat=True`.

**Benchmarks.** On DMR, MemGPT with GPT-4-turbo achieves **93.4%** accuracy (up from 38.7% baseline for GPT-3.5). On LoCoMo, Letta's filesystem agent with GPT-4o-mini scored **74.0%**, outperforming Mem0ᵍ's 68.5%. However, the A-MAC paper reports MemGPT's F1 at only ~0.324 versus A-MAC's 0.583. Token overhead is high: ~**16,900 tokens per memory operation** versus ~1,200 for newer systems like A-MEM.

**Failure modes.** Weaker models produce bad JSON and fail to use memory tools correctly — ~90% failure rates reported with non-GPT-4 models in early versions. Recursive summarization is inherently lossy; critical details can vanish. The agent often **stops paging through retriever results prematurely**, missing relevant information. No mechanism for verifying factual correctness before memory admission — hallucinations can be stored permanently. Core memory blocks (2K characters) are small; overflow requires explicit agent action.

**Evolution from MemGPT to Letta V1.** The October 2025 Letta V1 architecture decoupled from tool calling: assistant messages are now native (not via `send_message` tool), reasoning uses the Responses API natively, and the heartbeat mechanism was removed. Memory functions evolved to `memory_insert/replace/rethink/finish_edits`. Sleep-time agents handle background memory maintenance. The core two-tier hierarchy persists.

**Self-hostability.** Docker image bundles PostgreSQL internally. `pip install letta` with SQLite default works for development. Production deployments need PostgreSQL with pgvector. Horizontal scaling via Kubernetes supported. REST API on port 8283. SDKs in Python and TypeScript.

---

## Memora (ELZAI): dual-model architecture with memory provenance

Memora is a **graph+vector hybrid** memory system with a notably clean multi-tenant design: Organization → User → Agent → Interaction → Messages/Memories.

**Storage model.** Neo4j stores the organizational hierarchy and provenance chains linking every memory back to its source messages. Qdrant stores memory embeddings for semantic similarity search. IDs use `shortuuid` for organizational entities and standard `uuid4` for memory IDs (vector DB compatibility).

**Write pipeline.** Conversations are saved as interactions (lists of role/content message dicts). An extraction LLM processes the interaction to extract discrete memory facts. When an existing interaction is updated, Memora compares with the existing record — if differences are found, it truncates from that point and replaces. Old memories from truncated messages remain but are unlinked.

**Retrieval pipeline.** Three search modes: `search_memories_as_one` (consolidated, sorted by relevance), `search_memories_as_batch` (separate per-query results), and `recall_memories_for_message` (LLM generates search queries from the user's message, retrieves, then filters). The system uses **two separate LLM roles**: a fast model (e.g., Mixtral-8x7b) for search query generation/filtering and a powerful model for memory extraction. Supports filtering out previously-recalled memory IDs.

**Temporal handling and unique innovations.** Each memory includes `obtained_at` timestamps. `get_user_memory_history()` returns all versions of a memory in descending chronological order. The dual-model approach (fast search + powerful extraction) and full memory provenance linking back to source messages are Memora's key differentiators. Fully self-hostable with Neo4j + Qdrant. No published benchmark results.

---

## Notable systems worth studying

### Cognee: self-improving memory via graph refinement

Cognee (7K+ stars, $7.5M seed) implements three core operations across a poly-store backend (Neo4j/FalkorDB/Kuzu + Qdrant/Weaviate/Redis + SQLite/Postgres). `cognify` runs a six-stage pipeline (classify → check permissions → extract chunks → LLM entity extraction → summarize → embed + commit). `memify` is the unique innovation — post-ingestion graph refinement that prunes stale nodes, strengthens frequent connections, reweights edges based on usage signals, and adds derived facts. The graph **self-improves over time**. `search` offers **14 retrieval modes** from classic RAG to chain-of-thought graph traversal. Claims **92.5% accuracy** versus traditional RAG's 60%. A temporal pipeline elevates dates/times to first-class node types with built-in before/after/during relationships.

### MemoryOS: OS-inspired segmented-page memory management

MemoryOS (EMNLP 2025 Oral, arXiv:2506.06326) implements a three-tier hierarchy directly inspired by operating system memory management. Short-Term Memory overflows to Mid-Term Memory via dialogue-chain FIFO (organized as "pages" within "segments"), which consolidates into Long-Term Personal Memory (User KB + Agent Traits, each with fixed 100-entry FIFO queues). Retrieval uses a **heat score** combining semantic similarity, visit count, and recency factor. Reports **49.11% F1 improvement** and **46.18% BLEU-1 improvement** on LoCoMo with GPT-4o-mini, claiming SOTA in long-term memory management.

### HippoRAG: hippocampal indexing theory for retrieval

HippoRAG (NeurIPS 2024, arXiv:2405.14831) maps directly to hippocampal memory theory: the LLM serves as the neocortex, an embedding encoder as the parahippocampal region, and an open knowledge graph + **Personalized PageRank (PPR)** as the hippocampus. Passages are transformed into schemaless KGs via OpenIE triple extraction. Queries trigger NER-based entity identification, then PPR propagates activation through the KG from seed nodes, mimicking the densely connected CA3 sub-region. Achieves up to **20% improvement** over SOTA RAG on multi-hop QA while being **10–20x cheaper** and **6–13x faster** than iterative methods like IRCoT. HippoRAG 2 (arXiv:2502.14802) addresses the "concept-context tradeoff" where graph methods degraded on simple factual tasks, now outperforming standard RAG comprehensively on factual, sense-making, and associative memory tasks.

### MemoRAG: global memory via KV cache compression

MemoRAG (WWW 2025, arXiv:2409.05591) uses a **dual-system architecture**: a small, efficient memory model processes the entire database to form a global memory representation via KV cache compression, then generates "clues" (not final answers but pointers to relevant information) that guide retrieval for a separate heavy generator model. The memory model is fine-tuned with RLGF (Reinforcement Learning from Generation quality's Feedback). This handles **ambiguous/implicit information needs** where standard RAG fails because the query doesn't directly match passage text. Pre-trained memory models (Mistral-7B-based) are available on HuggingFace.

### Synapse: spreading activation with lateral inhibition

Synapse (arXiv:2601.02744) models memory as a dynamic episodic-semantic graph where relevance emerges from **spreading activation** inspired by the ACT-R cognitive architecture. When a query arrives, activation propagates through transitive paths with **lateral inhibition** (competing nodes suppress each other, solving the "Hub Explosion" problem), **temporal decay**, and fan-effect sparsity enforcement. Claims significant outperformance of SOTA on LoCoMo for complex temporal and multi-hop reasoning. The biologically-plausible approach to interference filtering and the built-in "right to be forgotten" through temporal decay are unique.

### OMEGA: local-first coding agent memory

OMEGA (Apache 2.0, omegamax.co) is a local-first MCP server using SQLite + bge-small-en-v1.5 ONNX embeddings + sqlite-vec. Its write pipeline is sophisticated: three-layer deduplication (SHA256 hash → content hash → embedding cosine with per-type Jaccard thresholds), evolution detection (55–95% overlap triggers append rather than duplicate), auto-capture of decisions and debugging outcomes, and typed graph edges (related, supersedes, contradicts). Claims **#1 on LongMemEval** with 95.4% task-averaged accuracy (466/500). Runs fully local at ~337 MB RAM with zero API dependencies. Created the MemoryStress benchmark testing memory degradation at 1,000 sessions / 583 facts / 10 months.

### Other systems in brief

**Supermemory** (supermemory.ai, $3M funding) claims #1 on LongMemEval, LoCoMo, and ConvoMem benchmarks. Its Memory Router is a zero-code integration — prepend an endpoint to your existing LLM provider URL. Features intelligent temporal decay (time-aware facts auto-expire) and AST-aware code chunking with 28-point recall improvement. **Theanine** (arXiv:2406.10996) preserves outdated memories and links them via temporal/causal **memory timelines**, providing context about how facts evolved. **A-MEM** (NeurIPS 2025, arXiv:2502.12110) applies the **Zettelkasten method** to agent memory with dynamic indexing and self-organizing note networks. **AriGraph** (IJCAI 2025) integrates episodic and semantic memory in a unified graph for interactive environments. **LangMem** (LangChain) supports three memory types mirroring human cognition (semantic, episodic, procedural) with background "subconscious" processing via ReflectionExecutor. **CrewAI's Cognition Memory** rebuilds memory operations as agentic flows — "the memory system is an agentic system built on the same platform." **Generative Agents** (UIST 2023) remains the foundational architecture with its tri-score retrieval (α·recency + β·importance + γ·relevance) and emergent social behaviors from 25 simulated agents.

---

## Research findings that should guide system design

### Retrieval quality is the primary bottleneck

The "Diagnosing Retrieval vs Utilization Bottlenecks" paper (Yuan et al., March 2026, arXiv:2603.02473) ran a **3×3 factorial study** crossing three write strategies (raw chunks, extracted facts, summarized episodes) against three retrieval methods (cosine, BM25, hybrid reranking) on 1,540 LoCoMo questions. The results are unambiguous: **hybrid reranking achieves 77.2% accuracy** regardless of write strategy, while BM25 alone drops to 57.1%. Retrieval failure accounts for **11–46% of all errors** depending on configuration (46.3% under BM25 + Extracted Facts, dropping to 11.4% under hybrid + raw chunks). Utilization failures remain stable at 4–8% across all configurations. The paper's most striking finding: raw chunked storage with zero LLM calls matches or outperforms expensive extraction pipelines when paired with hybrid reranking, achieving a **79.0% beneficial utilization rate**.

### Three-way hybrid retrieval outperforms two-way

IBM's Blended RAG paper (Sawarkar et al., arXiv:2404.07220) demonstrates that combining BM25 + dense vectors (KNN) + sparse encoder vectors (ELSER) is the **optimal retrieval configuration**. On Natural Questions, three-way hybrid achieves **88.77% top-10 retrieval accuracy** and NDCG@10 of **0.67** (5.8% above the prior benchmark of 0.633 from monoT5-3B). On TREC-COVID: **98% top-10 accuracy** with NDCG@10 of **0.87** (8.2% above benchmark). F1 scores are **50% higher** than prior benchmarks without any dataset-specific fine-tuning. The paper notes sparse vectors alone cannot cover abbreviations, jargon, and multilingual terms — BM25 remains necessary as a complement.

### Hierarchical retrieval captures what flat retrieval misses

RAPTOR (ICLR 2024, arXiv:2401.18059) builds a hierarchical tree by recursively clustering ~100-token chunks via SBERT embeddings, summarizing each cluster with an LLM, re-embedding, and repeating. On QuALITY, RAPTOR + GPT-4 improves best performance by **20% absolute accuracy**. Intermediate tree layers contribute significantly — not just root or leaf nodes. The key insight: clustering captures distant interdependencies that adjacency-based chunking strategies miss entirely.

### Memory architecture matters more than model scale

AMA-Bench (arXiv:2602.22769, February 2026) finds **memory architecture choice accounts for score ranges up to 0.45**, while scaling from 8B to 32B parameters provides only **marginal improvements averaging 0.038**. The "Memory for Autonomous LLM Agents" survey (arXiv:2603.07670, March 2026) reinforces that "long context is not memory" — despite 200K+ token windows, long-context models consistently underperform purpose-built memory systems. The same survey argues "forgetting is not a bug; it is a feature" — essential for robustness, privacy, and efficiency.

---

## Comparative architecture table

| System | Storage | Write LLM Calls | Retrieval Method | Retrieval LLM Calls | Temporal Model | Self-Hosted | Best Benchmark |
|--------|---------|-----------------|------------------|---------------------|----------------|-------------|----------------|
| **OpenClaw** | Markdown + SQLite (FTS5 + vec0) | 0 (agent-directed) | Hybrid BM25+vector, optional MMR | 0 | Exponential decay (30d half-life) | ✅ Full | No formal benchmarks |
| **Mem0** | Qdrant + Neo4j + SQLite | 1+n per add | Vector + graph (parallel) | 0 (vector) / 1 (graph) | Soft-delete with timestamps | ✅ Full | 68.5% LoCoMo J-score |
| **Zep/Graphiti** | Neo4j/FalkorDB/Kuzu | 6–10 per episode | Cosine + BM25 + BFS (parallel) | 0 (default) | Bi-temporal 4-timestamp edges | ✅ (Graphiti) | 94.8% DMR, +18.5% LongMemEval |
| **Letta/MemGPT** | PostgreSQL/pgvector | Agent-directed | Embedding cosine + text + date-range | 0 | Timestamps + FIFO recency | ✅ Full | 74.0% LoCoMo, 93.4% DMR |
| **Memora** | Neo4j + Qdrant | Per-interaction extraction | Dual-model search + filter | 1 (query gen) | Timestamps + version history | ✅ Full | None published |
| **MemoryOS** | Three-tier hierarchical | STM→MTM→LPM FIFO | Heat score (sim + visits + recency) | 0 | Heat-score decay | ✅ OSS | +49.11% F1 on LoCoMo |
| **HippoRAG** | KG + embeddings | Per-passage (OpenIE) | PPR graph traversal | 1 (NER) | Implicit in KG | ✅ Research | +20% multi-hop QA |
| **Cognee** | Poly-store (6+ backends) | Per-cognify pipeline | 14 retrieval modes | Varies | Temporal pipeline (events as nodes) | ✅ OSS + commercial | 92.5% accuracy claim |
| **OMEGA** | SQLite + sqlite-vec | Auto-capture + dedup | Semantic + graph edges | 0 | Decay + contradiction supersession | ✅ Full (local) | 95.4% LongMemEval |

---

## What works, what fails, and what to borrow for MemoryWeave

**Retrieval is where to invest first.** Every independent study converges here. Hybrid retrieval (BM25 + dense vector minimum, ideally three-way with sparse) with reranking consistently outperforms any single method by 15–20+ percentage points. OpenClaw's 70/30 vector/BM25 weighted merge is a reasonable starting default. Graphiti's parallel cosine + BM25 + BFS with RRF fusion is more sophisticated. IBM's data suggests adding a sparse encoder (ELSER-style) is worth the complexity.

**Write-time extraction has diminishing returns.** The Diagnosing paper's most counterintuitive finding is that raw chunks with good retrieval beat extracted facts with mediocre retrieval. Mem0's multi-call extraction pipeline adds latency and cost while losing details the LLM deems non-salient. OpenClaw's agent-directed writes avoid extraction loss entirely but depend on LLM judgment. A pragmatic middle ground: store raw content as ground truth (like Graphiti's episodic subgraph) and extract structured facts as a supplementary index.

**Temporal modeling is underserved but critical.** Graphiti's bi-temporal model is the gold standard — four timestamps per edge enabling both real-world and system-knowledge point-in-time queries. Theanine's insight that outdated memories are valuable (providing context about change) deserves incorporation. MemoryOS's heat-score decay and OpenClaw's exponential half-life with evergreen exemptions are simpler but functional approaches.

**Graceful degradation prevents production disasters.** OpenClaw's fallback chain (sqlite-vec → JS cosine → BM25-only) is the model to follow. Systems that hard-fail when a component is unavailable (structured output parsing failures in Graphiti with non-OpenAI models, Mem0's dimension mismatches) create production brittleness.

**LLM coupling is the hidden cost.** Graphiti requires 6–10 LLM calls per episode ingestion; Mem0 requires 1+n per add. Zero-LLM retrieval (Graphiti, OpenClaw builtin, OMEGA) is a major architectural advantage — retrieval happens far more often than writes, so eliminating LLM calls from the read path dramatically reduces cost and latency. The Diagnosing paper suggests even zero-LLM writes (raw chunks) can work if retrieval is strong enough.

**Unique ideas worth borrowing.** OpenClaw's pre-compaction flush (prompting the agent to save context before summarization). Graphiti's bi-temporal edges and deterministic MinHash/LSH deduplication front-end. Cognee's `memify` for self-improving graphs. HippoRAG's Personalized PageRank for associative retrieval. Synapse's spreading activation with lateral inhibition. OMEGA's three-layer deduplication and evolution detection. MemoRAG's clue-based retrieval for ambiguous queries. Memora's dual-model approach separating fast search from powerful extraction.

**No single system wins across all dimensions.** MemoryAgentBench (ICLR 2026) tests four competencies — accurate retrieval, test-time learning, long-range understanding, and conflict resolution — and finds no single memory paradigm sufficient across all four. Multi-hop conflict resolution remains unsolved: all methods achieve **single-digit accuracy**. The practical takeaway for MemoryWeave: design for composability, allowing different memory strategies for different competencies, rather than seeking a single unified architecture.