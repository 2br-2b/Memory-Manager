# Archive disclaimer

I never got too far with this project, but you're free to grab whatever parts/ideas you like and use them for your own projects! Just [let me know that you did it](https://codegito.xyz/send-me-a-memo/) and give me credit!

# PersisTag

PersisTag is a self-hosted, long-term memory service for LLM agents. It ingests conversation turns, extracts and stores durable facts, and surfaces relevant memories at retrieval time — so your agents actually remember things across sessions. It exposes a REST API, an MCP server (14 tools for direct use with Claude Desktop / Claude Code), and a React management UI. The repository is organized as an Nx workspace with JavaScript/TypeScript apps and packages under `src/apps/` and `src/packages/`, alongside the Python backend package in `src/persistag/`.

---

## What's included

- **Ingestion pipeline** — entropy filter → LLM extraction → contradiction detection → tagging → embed → store (async, Postgres-queued)
- **Hybrid retrieval** — dense + BM25 sparse (Qdrant server-side RRF) → temporal decay → cross-encoder reranking → MMR diversity
- **MCP server** — 14 tools covering ingest, retrieve, tag management, pinning, clarification questions, and admin
- **React management UI** — browse, search, pin, and delete memories; manage the tag tree
- **Hierarchical tag system** — LLM-assigned at ingest, nightly consolidation merges near-duplicates
- **Prometheus metrics** — ingestion throughput, retrieval latency, queue depth, worker health
- **Helm chart** — production-ready Kubernetes deployment in `deploy/helm/`

---

## Quick Start

### Step 1: Clone the repo

```bash
git clone https://github.com/your-org/persistag.git
cd persistag
```

### Step 2: Run the start script

**Linux / macOS:**
```bash
chmod +x start.sh
./start.sh
```

**Windows (PowerShell):**
```powershell
.\start.ps1
```

> If PowerShell blocks the script, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` first.

On the first run, the script walks you through a short setup wizard:

- Which LLM backend to use (Ollama, OpenAI, Anthropic, Groq, OpenRouter, or manual)
- Which embedding model to use
- An admin API key for PersisTag (auto-generated if you leave it blank)

It writes `.env`, then spins up the full Docker stack. At the end it prints the service URLs and your API key.

On subsequent runs, the script skips the wizard and just (re)starts the stack.

> **Note:** `.env` contains your API keys in plaintext. It is gitignored — do not commit it.

### Step 3: Connect to Claude Desktop or Claude Code

The repo ships with a `.mcp.json` file. Point your MCP client at it and paste in the API key shown at the end of `./start.sh`.

See the [Connecting to Claude](#connecting-to-claude) section below for the exact config snippet.

---

## Connecting to Claude

### Claude Code (`.mcp.json`)

The file is already in the repo root. It looks like this:

```json
{
  "mcpServers": {
    "persistag": {
      "type": "http",
      "url": "http://localhost:8005/mcp",
      "headers": {
        "X-API-Key": "<your-api-key>"
      }
    }
  }
}
```

Replace `<your-api-key>` with the key shown at the end of `./start.sh` (or the value of `PERSISTAG_AUTH__API_KEYS` in your `.env`).

### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "persistag": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/client-http", "http://localhost:8005/mcp"],
      "env": {
        "MCP_API_KEY": "<your-api-key>"
      }
    }
  }
}
```

---

## Configuration

All settings are environment variables prefixed `PERSISTAG_`. Double underscores (`__`) navigate nested settings. Edit `.env` to change them.

| Variable | Default | Description |
|---|---|---|
| `PERSISTAG_PIPELINE_LLM__MODEL` | `ollama/mistral:7b-instruct` | LiteLLM model string for the internal pipeline LLM |
| `PERSISTAG_PIPELINE_LLM__API_BASE` | `http://localhost:11434` | API base URL (Ollama default; docker-compose overrides to `http://ollama:11434`) |
| `PERSISTAG_EMBEDDING__MODEL` | `nomic-embed-text` | Embedding model name |
| `PERSISTAG_EMBEDDING__BASE_URL` | `http://localhost:11434/v1` | Embedding API base |
| `PERSISTAG_EMBEDDING__DIMENSION` | `768` | Vector dimension (must match the model) |
| `PERSISTAG_RETRIEVAL__MMR_ENABLED` | `true` | Enable MMR diversity reranking |
| `PERSISTAG_RETRIEVAL__MMR_LAMBDA` | `0.7` | MMR lambda (0 = max diversity, 1 = max relevance) |
| `PERSISTAG_INGESTION__ENTROPY_THRESHOLD` | `0.35` | Minimum entropy score for a turn to be extracted |
| `PERSISTAG_RETRIEVAL__SYSTEM_CONTEXT_BOOST` | `1.2` | Score multiplier for memories matching the `system_context` tag |
| `PERSISTAG_CONSOLIDATION__CRON` | `0 3 * * *` | Nightly consolidation schedule; set to `"disabled"` to use an external scheduler |
| `PERSISTAG_CONSOLIDATION__STALE_SESSION_HOURS` | `24` | Hours before SESSION-scoped memories are expired |
| `PERSISTAG_CONSOLIDATION__MAX_ACTIVE_QUESTIONS` | `10` | Max pending clarification questions per user |
| `PERSISTAG_CONSOLIDATION__QUESTION_STALE_DAYS` | `7` | Days before presented questions are auto-dismissed |
| `PERSISTAG_CONSOLIDATION__MAX_QUESTION_LENGTH` | `500` | Max character length of a generated question |
| `PERSISTAG_AUTH__MODE` | `api_key` | `none`, `api_key`, or `proxy`. Defaults to `api_key` in docker-compose. |
| `PERSISTAG_AUTH__API_KEYS` | `` | Comma-separated master API keys (required when `mode=api_key`) |

---

## LLM options

PersisTag uses [LiteLLM](https://docs.litellm.ai/docs/providers) for the internal pipeline LLM. Any LiteLLM-compatible model string works:

```bash
# Local (Ollama) — recommended for homelab
PERSISTAG_PIPELINE_LLM__MODEL=ollama/mistral:7b-instruct
PERSISTAG_PIPELINE_LLM__MODEL=ollama/mistral:7b-instruct-q4  # quantized, uses less RAM

# OpenAI
PERSISTAG_PIPELINE_LLM__MODEL=openai/gpt-4o-mini
PERSISTAG_PIPELINE_LLM__API_BASE=   # leave blank for cloud

# Anthropic
PERSISTAG_PIPELINE_LLM__MODEL=anthropic/claude-haiku-4-5

# Groq (fast, generous free tier)
PERSISTAG_PIPELINE_LLM__MODEL=groq/llama-3.1-8b-instant

# OpenRouter
PERSISTAG_PIPELINE_LLM__MODEL=openrouter/meta-llama/llama-3.1-8b-instruct
```

---

## API

Interactive docs at http://localhost:8005/docs

All `/api/v1/*` endpoints require an `X-API-Key` header when auth is enabled (the default).

### Ingest a memory

```bash
curl -X POST http://localhost:8005/api/v1/ingest/turn \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-key>" \
  -d '{
    "user_id": "john",
    "session_id": "session-001",
    "turn_index": 0,
    "role": "user",
    "content": "I really enjoy hiking and rock climbing on weekends"
  }'
```

Response:
```json
{"job_id": "...", "status": "queued", "skipped": false}
```

### Check job status

```bash
curl http://localhost:8005/api/v1/ingest/job/{job_id} \
  -H "X-API-Key: <your-key>"
```

### Retrieve memories

```bash
curl -X POST http://localhost:8005/api/v1/retrieve \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-key>" \
  -d '{
    "user_id": "john",
    "query": "What outdoor activities does this person enjoy?",
    "top_k": 5
  }'
```

### List memories

```bash
curl "http://localhost:8005/api/v1/memories?user_id=john&status=valid&sort=importance" \
  -H "X-API-Key: <your-key>"
```

### Pin a memory (always retrieved regardless of age)

```bash
curl -X PATCH http://localhost:8005/api/v1/memories/{memory_id} \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-key>" \
  -d '{"pinned": true}'
```

### List tags

```bash
curl http://localhost:8005/api/v1/tags \
  -H "X-API-Key: <your-key>"
```

### Create a tag

```bash
curl -X POST http://localhost:8005/api/v1/tags \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-key>" \
  -d '{"path": "person.preferences.music", "description": "Music preferences and genres"}'
```

### Merge two tags

```bash
curl -X POST http://localhost:8005/api/v1/tags/person.preferences.hiking/merge \
  -H "Content-Type: application/json" \
  -H "X-API-Key: <your-key>" \
  -d '{"merge_into": "person.preferences.outdoor-activities"}'
```

### Admin stats

```bash
curl http://localhost:8005/api/v1/admin/stats/john \
  -H "X-API-Key: <your-key>"
```

---

## Repository layout

```text
src/
├── apps/
│   └── web-ui/          # Nx-managed React/Vite app
├── packages/
│   ├── api-client/      # Shared TS client helpers for current/future apps
│   └── api-types/       # Shared contract package for generated OpenAPI types
└── persistag/           # Python FastAPI backend
```

Root JavaScript tooling lives in `package.json`, `pnpm-workspace.yaml`, and `nx.json`. Use `pnpm install` at the repo root to install workspace dependencies, then run Nx targets such as `pnpm nx run web-ui:dev`.

The shared TypeScript API contract is generated from the Python FastAPI app. Run `pnpm generate:api-types` to refresh `@persistag/api-types`, or `pnpm check:api-types` to verify the generated files are current.

## Running tests

```bash
# Unit tests only (no external services needed)
uv run pytest tests/unit/ -v

# Integration tests (requires running Postgres + Qdrant + embedding model)
docker compose --profile db up -d
INTEGRATION_TESTS=1 uv run pytest tests/integration/ -v

# Web UI typecheck via Nx
pnpm install
pnpm nx run web-ui:lint
```

---

## Architecture

```
                        ┌──────────────────────────────────────────────┐
                        │                 Clients                      │
                        │  Claude Desktop / Claude Code / HTTP clients │
                        └────────┬────────────────┬────────────────────┘
                                 │ MCP             │ REST / UI
                                 ▼                 ▼
                        ┌────────────────────────────────┐
                        │        FastAPI  (main.py)      │
                        │                                │
                        │  /mcp/*   MCP server (14 tools)│
                        │  /api/v1  REST API             │
                        │  /        React UI (static)    │
                        └──────┬──────────────┬──────────┘
                               │              │
                  Ingest        │              │  Retrieve
                               ▼              ▼
              ┌────────────────────┐  ┌──────────────────────────┐
              │  IngestionService  │  │    RetrievalService       │
              │                   │  │                           │
              │  entropy_score()  │  │  embed query              │
              │  → episodic_log   │  │  → Qdrant hybrid search   │
              │  → ingestion_jobs │  │    (dense + BM25, RRF)    │
              └────────┬──────────┘  │  → temporal decay         │
                       │             │  → cross-encoder rerank   │
              [Background Worker]    │  → MMR diversity           │
                       │             └──────────────────────────┘
                       ▼
              Stage 2: LLM extraction (LiteLLM)
              Stage 3: Contradiction detection
              Stage 4: Tag assignment
              Stage 5: Embed + store
                       │
                       ▼
            ┌──────────────────────┐
            │  Postgres  │  Qdrant │
            │  memories  │  dense  │
            │  tags      │  sparse │
            │  jobs      │  (BM25) │
            └──────────────────────┘
```
