#!/usr/bin/env bash
set -euo pipefail

# ── MemoryWeave start.sh ──────────────────────────────────────────────────────
# Sets up .env (interactive wizard on first run) and starts the Docker stack.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── Colour helpers ────────────────────────────────────────────────────────────
bold=$'\e[1m'
green=$'\e[32m'
yellow=$'\e[33m'
red=$'\e[31m'
reset=$'\e[0m'

info()    { printf "%s\n" "$*"; }
success() { printf "${green}%s${reset}\n" "$*"; }
warn()    { printf "${yellow}%s${reset}\n" "$*"; }
error()   { printf "${red}%s${reset}\n" "$*" >&2; }

# ── Preflight checks ─────────────────────────────────────────────────────────
if ! command -v docker &>/dev/null; then
  error "docker is not installed or not in PATH."
  error "Install Docker Desktop: https://docs.docker.com/get-docker/"
  exit 1
fi

if ! docker compose version &>/dev/null; then
  error "'docker compose' (v2) is not available."
  error "Update Docker Desktop, or install the compose plugin:"
  error "  https://docs.docker.com/compose/install/"
  exit 1
fi

# ── Helper: generate a random token ──────────────────────────────────────────
generate_token() {
  local prefix="${1:-mw}"
  if command -v openssl &>/dev/null; then
    printf "%s-%s" "$prefix" "$(openssl rand -hex 16)"
  else
    # Fallback: date + process ID piped through md5sum or cksum
    local raw
    if command -v md5sum &>/dev/null; then
      raw="$(date +%s%N$$  | md5sum | cut -d' ' -f1)"
    else
      raw="$(date +%s%N$$ | cksum | cut -d' ' -f1)"
    fi
    printf "%s-%s" "$prefix" "$raw"
  fi
}

# ── Setup wizard ─────────────────────────────────────────────────────────────
if [[ ! -f ".env" ]]; then
  if [[ ! -f ".env.example" ]]; then
    error ".env.example not found. Are you running this from the repo root?"
    exit 1
  fi

  info ""
  info "${bold}MemoryWeave first-run setup${reset}"
  info "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  info "This wizard will write a .env file for you. You can edit it"
  info "afterwards and re-run ./start.sh at any time."
  info ""

  # ── Step 1: LLM backend ───────────────────────────────────────────────────
  info "Which LLM backend should MemoryWeave use for its internal pipeline"
  info "(extraction, tagging, contradiction detection)?"
  info ""
  info "  1) Ollama (local, free — recommended for homelab)"
  info "  2) OpenAI"
  info "  3) Anthropic"
  info "  4) Groq (fast, generous free tier)"
  info "  5) OpenRouter"
  info "  6) Other (enter manually)"
  info ""
  read -rp "Choice [1]: " llm_choice
  llm_choice="${llm_choice:-1}"

  llm_model=""
  llm_api_base=""
  llm_api_key_var=""
  llm_api_key_val=""
  use_ollama=false
  use_ollama_docker=false

  case "$llm_choice" in
    1)
      use_ollama=true
      read -rp "Ollama model [ollama/mistral:7b-instruct]: " llm_model
      llm_model="${llm_model:-ollama/mistral:7b-instruct}"
      info ""
      info "Where is Ollama running?"
      info "  1) On this machine (native install) — I start Ollama myself"
      info "  2) Inside Docker Compose — let the stack manage it"
      info ""
      read -rp "Choice [1]: " ollama_host_choice
      ollama_host_choice="${ollama_host_choice:-1}"
      if [[ "$ollama_host_choice" == "2" ]]; then
        use_ollama_docker=true
        # docker-compose overrides MEMORYWEAVE_PIPELINE_LLM__API_BASE to http://ollama:11434
        llm_api_base="http://localhost:11434"
      else
        use_ollama_docker=false
        read -rp "Ollama URL [http://localhost:11434]: " llm_api_base
        llm_api_base="${llm_api_base:-http://localhost:11434}"
        warn ""
        warn "Note: when running in Docker, the MemoryWeave container needs to reach"
        warn "your host's Ollama. On Linux use http://172.17.0.1:11434 or"
        warn "http://host-gateway:11434; on Docker Desktop use http://host.docker.internal:11434."
        warn "Update MEMORYWEAVE_PIPELINE_LLM__API_BASE in .env if needed."
      fi
      ;;
    2)
      read -rp "OpenAI model [openai/gpt-4o-mini]: " llm_model
      llm_model="${llm_model:-openai/gpt-4o-mini}"
      llm_api_base=""
      llm_api_key_var="OPENAI_API_KEY"
      warn ""
      warn "This key will be stored in plaintext in .env — do not commit that file."
      read -rp "OpenAI API key (sk-...): " llm_api_key_val
      ;;
    3)
      read -rp "Anthropic model [anthropic/claude-haiku-4-5]: " llm_model
      llm_model="${llm_model:-anthropic/claude-haiku-4-5}"
      llm_api_base=""
      llm_api_key_var="ANTHROPIC_API_KEY"
      warn ""
      warn "This key will be stored in plaintext in .env — do not commit that file."
      read -rp "Anthropic API key (sk-ant-...): " llm_api_key_val
      ;;
    4)
      read -rp "Groq model [groq/llama-3.1-8b-instant]: " llm_model
      llm_model="${llm_model:-groq/llama-3.1-8b-instant}"
      llm_api_base=""
      llm_api_key_var="GROQ_API_KEY"
      warn ""
      warn "This key will be stored in plaintext in .env — do not commit that file."
      read -rp "Groq API key (gsk_...): " llm_api_key_val
      ;;
    5)
      read -rp "OpenRouter model [openrouter/meta-llama/llama-3.1-8b-instruct]: " llm_model
      llm_model="${llm_model:-openrouter/meta-llama/llama-3.1-8b-instruct}"
      llm_api_base=""
      llm_api_key_var="OPENROUTER_API_KEY"
      warn ""
      warn "This key will be stored in plaintext in .env — do not commit that file."
      read -rp "OpenRouter API key: " llm_api_key_val
      ;;
    6)
      read -rp "LiteLLM model string (e.g. openai/gpt-4o): " llm_model
      read -rp "API base URL (leave blank for cloud providers): " llm_api_base
      warn ""
      warn "This key will be stored in plaintext in .env — do not commit that file."
      read -rp "API key env var name (e.g. OPENAI_API_KEY, or leave blank): " llm_api_key_var
      if [[ -n "$llm_api_key_var" ]]; then
        read -rp "Value for $llm_api_key_var: " llm_api_key_val
      fi
      ;;
    *)
      error "Invalid choice '$llm_choice'. Run ./start.sh again."
      exit 1
      ;;
  esac

  # ── Step 2: Embedding model ───────────────────────────────────────────────
  embed_provider="openai_compat"
  embed_model="nomic-embed-text"
  embed_base_url="http://localhost:11434/v1"
  embed_api_key="none"
  embed_dimension="768"

  if [[ "$use_ollama" == "true" ]]; then
    # Ollama LLM chosen — default embedding to nomic-embed-text via Ollama
    embed_provider="openai_compat"
    embed_model="nomic-embed-text"
    embed_base_url="http://localhost:11434/v1"
    embed_api_key="none"
    embed_dimension="768"
  else
    info ""
    info "Which embedding model should MemoryWeave use?"
    info ""
    info "  1) Ollama nomic-embed-text (still needs local Ollama running)"
    info "  2) sentence-transformers BAAI/bge-small-en-v1.5 (no Ollama, runs in-process, slower)"
    info "  3) OpenAI text-embedding-3-small (requires OPENAI_API_KEY)"
    info ""
    read -rp "Choice [1]: " embed_choice
    embed_choice="${embed_choice:-1}"

    case "$embed_choice" in
      1)
        embed_provider="openai_compat"
        embed_model="nomic-embed-text"
        embed_base_url="http://localhost:11434/v1"
        embed_api_key="none"
        embed_dimension="768"
        ;;
      2)
        embed_provider="sentence_transformers"
        embed_model="BAAI/bge-small-en-v1.5"
        embed_base_url=""
        embed_api_key="none"
        embed_dimension="384"
        ;;
      3)
        embed_provider="openai_compat"
        embed_model="text-embedding-3-small"
        embed_base_url="https://api.openai.com/v1"
        embed_dimension="1536"
        if [[ -n "${OPENAI_API_KEY:-}" ]]; then
          embed_api_key="$OPENAI_API_KEY"
        elif [[ "${llm_api_key_var:-}" == "OPENAI_API_KEY" ]]; then
          embed_api_key="$llm_api_key_val"
        else
          warn ""
          warn "This key will be stored in plaintext in .env — do not commit that file."
          read -rp "OpenAI API key for embeddings (sk-...): " embed_api_key
        fi
        ;;
      *)
        error "Invalid choice '$embed_choice'. Run ./start.sh again."
        exit 1
        ;;
    esac
  fi

  # ── Step 3: MemoryWeave admin API key ────────────────────────────────────
  default_mw_key="$(generate_token "mw")"
  info ""
  info "Set an admin API key for MemoryWeave."
  info "This is the key you'll use in Claude Desktop / MCP clients to"
  info "authenticate with MemoryWeave."
  info ""
  read -rp "Admin API key [${default_mw_key}]: " mw_api_key
  mw_api_key="${mw_api_key:-$default_mw_key}"

  # ── Write .env ────────────────────────────────────────────────────────────
  info ""
  info "Writing .env …"

  # Start from the example file so all comments are preserved
  cp .env.example .env

  # Helper: replace a KEY=value line in .env (adds it if not found)
  set_env() {
    local key="$1"
    local val="$2"
    # Escape special characters in val for sed
    local escaped_val
    escaped_val="$(printf '%s\n' "$val" | sed 's/[\/&]/\\&/g')"
    if grep -q "^#\?${key}=" .env 2>/dev/null; then
      sed -i "s|^#\?${key}=.*|${key}=${escaped_val}|" .env
    else
      printf "\n%s=%s\n" "$key" "$val" >> .env
    fi
  }

  set_env "MEMORYWEAVE_PIPELINE_LLM__MODEL"   "$llm_model"
  set_env "MEMORYWEAVE_PIPELINE_LLM__API_BASE" "$llm_api_base"
  set_env "MEMORYWEAVE_EMBEDDING__PROVIDER"    "$embed_provider"
  set_env "MEMORYWEAVE_EMBEDDING__MODEL"       "$embed_model"
  set_env "MEMORYWEAVE_EMBEDDING__BASE_URL"    "$embed_base_url"
  set_env "MEMORYWEAVE_EMBEDDING__API_KEY"     "$embed_api_key"
  set_env "MEMORYWEAVE_EMBEDDING__DIMENSION"   "$embed_dimension"
  set_env "MEMORYWEAVE_AUTH__MODE"             "api_key"
  set_env "MEMORYWEAVE_AUTH__API_KEYS"         "$mw_api_key"

  if [[ -n "${llm_api_key_var:-}" && -n "${llm_api_key_val:-}" ]]; then
    set_env "$llm_api_key_var" "$llm_api_key_val"
  fi

  info ""
  success "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  success ".env written. Summary of what was set:"
  info ""
  info "  LLM model:        $llm_model"
  if [[ -n "$llm_api_base" ]]; then
    info "  LLM API base:     $llm_api_base"
  fi
  if [[ -n "${llm_api_key_var:-}" ]]; then
    info "  LLM key var:      $llm_api_key_var=<set>"
  fi
  info "  Embedding model:  $embed_model (provider: $embed_provider)"
  info "  Auth mode:        api_key"
  info "  MemoryWeave key:  $mw_api_key"
  info ""
  warn "  Reminder: .env contains secrets — do not commit it to version control."
  success "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

else
  # .env already exists — just confirm
  info ""
  info ".env already exists — skipping setup wizard."
fi

# ── Determine compose profiles ───────────────────────────────────────────────
profiles=("db" "app")

# Include the llm profile only when the user explicitly chose Docker-managed Ollama.
# (Checked both the wizard path and the re-run path via a sentinel in .env.)
if [[ "${use_ollama_docker:-false}" == "true" ]]; then
  profiles+=("llm")
elif [[ -f ".env" ]] && grep -q "^MEMORYWEAVE_OLLAMA_DOCKER=true" .env 2>/dev/null; then
  profiles+=("llm")
fi

# Persist the docker-ollama choice so re-runs without the wizard stay consistent
if [[ -f ".env" ]]; then
  if [[ "${use_ollama_docker:-false}" == "true" ]]; then
    if grep -q "^#\?MEMORYWEAVE_OLLAMA_DOCKER=" .env 2>/dev/null; then
      sed -i "s|^#\?MEMORYWEAVE_OLLAMA_DOCKER=.*|MEMORYWEAVE_OLLAMA_DOCKER=true|" .env
    else
      printf "\nMEMORYWEAVE_OLLAMA_DOCKER=true\n" >> .env
    fi
  elif [[ "${use_ollama:-false}" == "true" ]]; then
    # Explicitly local — write false so re-runs don't add the llm profile
    if grep -q "^#\?MEMORYWEAVE_OLLAMA_DOCKER=" .env 2>/dev/null; then
      sed -i "s|^#\?MEMORYWEAVE_OLLAMA_DOCKER=.*|MEMORYWEAVE_OLLAMA_DOCKER=false|" .env
    else
      printf "\nMEMORYWEAVE_OLLAMA_DOCKER=false\n" >> .env
    fi
  fi
fi

# Build the profile flags string for docker compose
profile_flags=""
for p in "${profiles[@]}"; do
  profile_flags="$profile_flags --profile $p"
done

# ── Launch ────────────────────────────────────────────────────────────────────
info ""
info "Starting MemoryWeave with profiles: ${profiles[*]}"
info "Running: docker compose${profile_flags} up -d --build"
info ""

# shellcheck disable=SC2086
if docker compose $profile_flags up -d --build; then
  compose_exit=0
else
  compose_exit=$?
fi

if [[ "$compose_exit" -ne 0 ]]; then
  error ""
  error "docker compose exited with code $compose_exit. Last 40 log lines:"
  error "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  docker compose logs --tail=40 || true
  error "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
  error ""
  error "Something went wrong. Check the logs above or run:"
  error "  docker compose logs -f"
  exit "$compose_exit"
fi

# ── Read the final API key from .env for the success message ─────────────────
final_mw_key=""
if [[ -f ".env" ]]; then
  final_mw_key="$(grep -E '^MEMORYWEAVE_AUTH__API_KEYS=' .env | cut -d'=' -f2- || true)"
fi

# ── Success ───────────────────────────────────────────────────────────────────
info ""
success "✓ MemoryWeave is running!"
info ""
info "  API:  http://localhost:8005"
info "  UI:   http://localhost:5173"
info "  Docs: http://localhost:8005/docs"
if [[ " ${profiles[*]} " == *" llm "* ]]; then
  info "  Ollama: http://localhost:11434"
fi
info ""
info "MCP config for Claude Desktop / Claude Code:"
info "  Use the file: .mcp.json  (already in this directory)"
if [[ -n "$final_mw_key" ]]; then
  info "  API key: ${final_mw_key}"
fi
info ""
info "To stop:                docker compose down"
info "To restart (no rebuild): docker compose${profile_flags} up -d"
info "To view logs:           docker compose logs -f memoryweave"
info ""
