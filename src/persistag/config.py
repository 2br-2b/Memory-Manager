"""
PersisTag configuration.

All settings can be overridden via environment variables using the prefix
PERSISTAG_ and double-underscores for nesting.

Examples:
    PERSISTAG_STORAGE__POSTGRES__DSN=postgresql://...
    PERSISTAG_PIPELINE_LLM__MODEL=ollama/llama3.1:8b
    PERSISTAG_EMBEDDING__MODEL=nomic-embed-text
"""
from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Optional

from persistag.auth import AuthMode
from persistag.models import ContradictionStrategy
from pydantic import BaseModel, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _csv(v: str) -> list[str]:
    """Split a comma-separated string into a stripped, non-empty list."""
    return [s.strip() for s in v.split(",") if s.strip()]


class EmbeddingProviderType(StrEnum):
    OPENAI_COMPAT = "openai_compat"
    SENTENCE_TRANSFORMERS = "sentence_transformers"


class LogFormat(StrEnum):
    JSON = "json"
    TEXT = "text"


class PostgresSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_STORAGE__POSTGRES__")
    dsn: str = "postgresql://postgres:postgres@localhost:5432/persistag"
    pool_size: int = 10


class QdrantSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_STORAGE__QDRANT__")
    url: str = "http://localhost:6333"
    api_key: Optional[str] = None
    collection_prefix: str = "pt_"


class StorageSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_STORAGE__")
    postgres: PostgresSettings = Field(default_factory=PostgresSettings)
    qdrant: QdrantSettings = Field(default_factory=QdrantSettings)


class PipelineLLMSettings(BaseSettings):
    """
    LLM used internally by PersisTag's pipeline for extraction, tagging,
    contradiction detection, and consolidation. NOT the host LLM.

    Uses LiteLLM — set model in LiteLLM format:
        ollama/llama3.1:8b
        openai/gpt-4o-mini
        anthropic/claude-haiku-4-5
        groq/llama-3.1-8b-instant
        openrouter/meta-llama/llama-3.1-8b-instruct

    See: https://docs.litellm.ai/docs/providers
    """
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_PIPELINE_LLM__")

    model: str = "ollama/mistral:7b-instruct"
    api_base: Optional[str] = "http://localhost:11434"  # For Ollama; None for cloud providers
    api_key: Optional[str] = None                        # Not needed for Ollama
    timeout_seconds: int = 60
    max_retries: int = 3
    temperature: float = 0.1   # Low temp for structured extraction tasks


class EmbeddingSettings(BaseSettings):
    """
    Embedding model for dense vectors. Separate from the pipeline LLM.
    Uses the OpenAI-compatible /v1/embeddings endpoint.
    For Ollama: set base_url to http://ollama:11434/v1
    """
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_EMBEDDING__")

    provider: EmbeddingProviderType = EmbeddingProviderType.OPENAI_COMPAT
    base_url: str = "http://localhost:11434/v1"
    api_key: str = "none"
    model: str = "nomic-embed-text"
    dimension: int = 768
    batch_size: int = 32
    cache_size: int = 1024  # LRU cache for embed_one(); 0 = disabled


class RerankerSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_RERANKER__")

    enabled: bool = True
    model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    device: str = "cpu"


class IngestionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_INGESTION__")

    entropy_threshold: float = 0.35
    max_facts_per_turn: int = 10
    contradiction_strategy: ContradictionStrategy = ContradictionStrategy.INVALIDATE_OLD
    async_workers: int = 4
    queue_poll_interval_ms: int = 500


class RetrievalSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_RETRIEVAL__")

    default_top_k: int = 10
    recall_candidates: int = 20
    temporal_decay_factor: float = 0.999   # per-hour, half-life ~29 days
    rerank_by_default: bool = True
    mmr_enabled: bool = True               # MMR diversity reranking
    mmr_lambda: float = 0.7               # 1.0 = pure relevance, 0.0 = pure diversity
    system_context_boost: float = 1.2     # Score multiplier for matching context.system.* tags


class TagSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_TAGS__")

    max_depth: int = 5
    cache_ttl_seconds: int = 60


class ConsolidationSettings(BaseSettings):
    """
    Settings for the nightly consolidation job.

    Set cron to "disabled" to skip the built-in scheduler entirely
    (e.g. when driven by an external cron system or Kubernetes CronJob).
    """
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_CONSOLIDATION__")

    cron: str = "0 3 * * *"
    split_threshold: int = 150
    merge_similarity_threshold: float = 0.92
    reflection_importance_threshold: float = 150.0
    stale_session_hours: int = 24
    max_active_questions: int = 10
    question_stale_days: int = 7
    max_question_length: int = 500
    max_questions_per_run: int = 20


class PipelineMCPServerConfig(BaseModel):
    """Definition of a single MCP server available to the pipeline LLM."""
    name: str
    command: str
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    available_in_stages: list[str] = Field(default_factory=list)


class MCPSettings(BaseSettings):
    """Settings for the MCP server process itself.

    PERSISTAG_MCP__API_KEY: a DB-stored pt- key whose bound user_id is used for all
    tool calls. Required when PERSISTAG_AUTH__MODE != none. The key must exist in the
    api_keys table and not be revoked.
    """
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_MCP__")

    api_key: Optional[str] = None


class PipelineMCPSettings(BaseSettings):
    """
    MCP tool plugins that the pipeline LLM can call during its own AI procedures.

    Set via PERSISTAG_PIPELINE_MCP_TOOLS as a JSON array:
        [{"name": "brave_search", "command": "npx", "args": [...],
          "env": {}, "available_in_stages": ["reflection"]}]
    """
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_PIPELINE_MCP__")

    tools: list[PipelineMCPServerConfig] = Field(default_factory=lambda: [])
    tool_call_max_rounds: int = 10


class AuthSettings(BaseSettings):
    """
    pydantic-settings ≥2.13 requires list fields to be JSON-encoded in env vars
    (e.g. '["a","b"]'). To keep the friendlier comma-separated format documented
    in .env.example, we store these two fields as str and expose them as list
    properties so all call sites continue to work unchanged.
    """
    model_config = SettingsConfigDict(env_prefix="PERSISTAG_AUTH__")

    mode: AuthMode = AuthMode.NONE
    # pydantic-settings ≥2.13 requires list fields to be JSON-encoded in env.
    # We store these as str and parse via properties so .env stays user-friendly.
    # The field_validator below also accepts list[str] so tests can pass lists directly.
    api_keys: str = Field(default="")
    allowed_origins: str = Field(default="http://localhost:5173,http://localhost:5174")
    # proxy mode settings — proxy_header is required when mode=proxy (no default by design)
    proxy_header: Optional[str] = None
    proxy_admin_group: Optional[str] = None

    @field_validator("api_keys", "allowed_origins", mode="before")
    @classmethod
    def _coerce_csv(cls, v: str | list[str] | None) -> str:
        if isinstance(v, list):
            return ",".join(v)
        if v is None:
            return ""
        return v

    @property
    def api_keys_list(self) -> list[str]:
        return _csv(self.api_keys)

    @property
    def allowed_origins_list(self) -> list[str]:
        return _csv(self.allowed_origins)

    def model_post_init(self, __context: object) -> None:
        if self.mode == "proxy" and self.proxy_header is None:
            raise ValueError(
                "PERSISTAG_AUTH__PROXY_HEADER is required when PERSISTAG_AUTH__MODE=proxy"
            )


class LoggingSettings(BaseModel):
    level: str = "INFO"
    format: LogFormat = LogFormat.TEXT
    trace_llm_calls: bool = False


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PERSISTAG_",
        env_nested_delimiter="__",
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
    )

    storage: StorageSettings = Field(default_factory=StorageSettings)
    pipeline_llm: PipelineLLMSettings = Field(default_factory=PipelineLLMSettings)
    pipeline_mcp: PipelineMCPSettings = Field(default_factory=PipelineMCPSettings)
    embedding: EmbeddingSettings = Field(default_factory=EmbeddingSettings)
    reranker: RerankerSettings = Field(default_factory=RerankerSettings)
    ingestion: IngestionSettings = Field(default_factory=IngestionSettings)
    retrieval: RetrievalSettings = Field(default_factory=RetrievalSettings)
    tags: TagSettings = Field(default_factory=TagSettings)
    consolidation: ConsolidationSettings = Field(default_factory=ConsolidationSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    mcp: MCPSettings = Field(default_factory=MCPSettings)
    logging: LoggingSettings = Field(default_factory=LoggingSettings)
    default_user_id: Optional[str] = None  # required when auth.mode=none (local dev)


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings
