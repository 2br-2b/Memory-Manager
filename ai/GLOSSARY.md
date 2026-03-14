# MemoryWeave — Glossary

Terms used in this project that might be unfamiliar.

---

## Infrastructure & Services

**Qdrant**
A vector database. Instead of searching by exact keyword matches, you search by *similarity* — "find me the 10 items most semantically similar to this." MemoryWeave stores memory embeddings here and uses it for hybrid search.

**PostgreSQL (Postgres)**
A relational database. Used here for structured data: memory metadata, tags, the job queue, the episodic log, and IDF scores. Think of it as the "spreadsheet" counterpart to Qdrant's "similarity engine."

**Docker / Docker Compose**
Docker packages an application and all its dependencies into a self-contained unit (a *container*). Docker Compose lets you define and run multiple containers together (e.g. Postgres + Qdrant + the app) with a single command.

**Helm / Helm Chart**
A package manager for Kubernetes. A Helm chart is a bundle of templates that describes how to deploy an application to a Kubernetes cluster.

**Kubernetes (K8s)**
A system for running and managing containers at scale across multiple machines. Planned for Stage 4.

**Ollama**
A tool for running LLMs locally on your own machine. MemoryWeave can use it as the pipeline LLM so no data leaves your network.

---

## AI / ML Concepts

**LLM (Large Language Model)**
The AI model doing text understanding and generation — e.g. GPT-4, Claude, Llama. MemoryWeave uses one *internally* (the pipeline LLM) for extraction, tagging, and contradiction detection, separate from whatever LLM the user is chatting with.

**Embedding / Vector**
A way to turn text into a list of numbers (a vector) that captures semantic meaning. Similar sentences produce similar vectors. This is what makes "find memories about outdoor hobbies" work even if the stored memory says "hiking."

**Embedding Model**
The model that converts text into vectors. MemoryWeave defaults to `nomic-embed-text` via Ollama, or can use `sentence-transformers` locally.

**BM25**
A classic text-search scoring algorithm (like what search engines use). It ranks documents by keyword frequency. MemoryWeave combines BM25 with vector search for better results — this is called *hybrid search*.

**Sparse Search**
Search using BM25-style keyword matching, where most values in the vector are zero. Complements dense vector search by catching exact keyword matches that semantic search might miss.

**Dense Search**
Search using full embedding vectors where most values are non-zero. Captures meaning and context rather than just exact words.

**Hybrid Search**
Combining dense (semantic) and sparse (keyword) search results. Qdrant merges them server-side using RRF.

**RRF (Reciprocal Rank Fusion)**
A formula for merging ranked lists from different search methods into a single ranked list. Used by Qdrant to combine dense + sparse results.

**Cross-Encoder / Reranker**
A second-pass model that re-scores search results more accurately than the initial retrieval. Slower but more precise — applied after the first-pass retrieval narrows the candidates.

**MMR (Maximal Marginal Relevance)**
An algorithm that balances relevance vs. diversity in search results. Prevents the top 5 results from all being nearly identical memories. Controlled by `MMR_LAMBDA` (0 = max diversity, 1 = max relevance).

**Temporal Decay**
Older memories are scored lower than recent ones during retrieval. A memory from 2 years ago is less likely to surface than one from last week, unless it's pinned.

**Entropy Score**
A rough measure of "how much new information is in this text?" Low-entropy text (e.g. "Ok", "Sure", "Thanks") is filtered out before extraction so the LLM isn't wasting time on noise.

---

## Architecture & Patterns

**LiteLLM**
A Python library that provides a unified interface to dozens of LLM providers (OpenAI, Anthropic, Ollama, Groq, etc.) using a consistent API. MemoryWeave uses it so the pipeline LLM can be swapped without code changes.

**MCP (Model Context Protocol)**
An open standard for connecting LLM hosts (Claude, Cursor, N8n, etc.) to external tools and services. Stage 2 of MemoryWeave adds an MCP server so any MCP-compatible host can use it as a memory backend without custom integration.

**FastAPI**
A Python web framework for building REST APIs. MemoryWeave's Stage 1 interface — used for testing and will underpin the MCP server.

**Alembic**
A database migration tool for SQLAlchemy. Manages changes to the Postgres schema over time (like version control for your database structure).

**SKIP LOCKED**
A Postgres feature for job queues. When a worker grabs a job row, it locks it. Other workers skip locked rows rather than waiting. This gives a simple, reliable queue without needing Redis or a separate message broker.

**Advisory Locks**
Postgres locks that your application controls explicitly (rather than automatic row locks). MemoryWeave uses them to prevent two workers from processing the same memory simultaneously.

**Bi-temporal Model**
Tracking two timelines for every fact: (1) when it was true *in the world*, and (2) when the system *learned* it. Enables point-in-time queries: "what did we know about this user as of last Tuesday?"

**Invalidation (vs. Deletion)**
Facts are never deleted — when a contradiction is found, the old memory is marked `invalidated` and a new one is created. The history is always preserved.

**TTL Cache**
A simple in-memory cache where entries expire after a set time (Time To Live). MemoryWeave uses one for the tag tree so it doesn't query Postgres on every ingestion.

**Postgres NOTIFY**
A Postgres pub/sub mechanism. When the tag tree changes, Postgres sends a NOTIFY event so the in-process cache knows to invalidate itself.

**IDF (Inverse Document Frequency)**
The "I" in TF-IDF. A measure of how rare a word is across all documents. Common words like "the" get low IDF scores; rare domain-specific words get high scores. Stored in a `bm25_idf` table in Postgres.

**HPA (Horizontal Pod Autoscaler)**
A Kubernetes feature that automatically scales the number of running pods up or down based on load. Planned for Stage 4.

---

## Project-Specific Terms

**Pipeline LLM**
The LLM used *internally* by MemoryWeave for extraction, tagging, and contradiction detection. Entirely separate from the host LLM the user is talking to.

**Host LLM**
The LLM the end user is actually chatting with (e.g. Claude in Claude.ai). It calls MemoryWeave via MCP to read/write memories.

**Episodic Log**
The raw append-only log of every conversation turn submitted to MemoryWeave. Ground truth — nothing is discarded before landing here.

**Memory Pinning**
A flag on a memory that makes it always appear in retrieval results regardless of age or decay score. Useful for critical facts ("user is allergic to peanuts").

**Consolidation Job**
A nightly background job that merges near-duplicate tags, re-checks memories that failed contradiction detection, and updates IDF scores.

**Contradiction Detection**
When a new memory is ingested, the pipeline LLM checks whether it contradicts any existing memories. If it does, the old memory is invalidated and the new one supersedes it.
