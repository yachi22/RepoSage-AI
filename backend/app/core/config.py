"""Application configuration loaded from environment variables."""

from functools import lru_cache
import json
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Typed runtime settings for the RepoSage AI backend."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "RepoSage AI"
    app_env: str = "development"
    app_version: str = "0.1.0"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"

    backend_host: str = "127.0.0.1"
    backend_port: int = Field(default=8000, ge=1, le=65535)

    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ]
    )

    # Repository ingestion & Tree-sitter parsing limits
    ingestion_clone_timeout_seconds: int = Field(default=60, ge=5, le=600)
    ingestion_max_repo_size_mb: int = Field(default=100, ge=1, le=2048)
    ingestion_max_file_count: int = Field(default=5000, ge=1, le=50000)
    ingestion_max_file_size_kb: int = Field(default=512, ge=1, le=10240)
    ingestion_temp_dir: str | None = None
    ingestion_max_jobs: int = Field(default=100, ge=1, le=10000)

    # Persistent relational storage & RAG/Vector settings (Milestone 3)
    database_url: str = "sqlite:///./data/reposage.db"
    chroma_persist_directory: str = "./data/chroma_db"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_expected_dimension: int | None = Field(default=384, ge=1)
    embedding_batch_size: int = Field(default=32, ge=1, le=512)
    embedding_normalize: bool = True
    vector_insert_batch_size: int = Field(default=64, ge=1, le=1000)
    search_default_top_k: int = Field(default=5, ge=1, le=50)
    search_max_top_k: int = Field(default=25, ge=1, le=100)
    search_max_query_length: int = Field(default=1000, ge=10, le=5000)

    # Groq LLM & Grounded RAG Question Answering (Milestone 4)
    groq_api_key: SecretStr | None = None
    groq_model: str = "llama-3.3-70b-versatile"
    groq_temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    groq_max_output_tokens: int = Field(default=1024, ge=64, le=8192)
    groq_timeout_seconds: float = Field(default=30.0, ge=1.0, le=300.0)
    rag_default_top_k: int = Field(default=5, ge=1, le=50)
    rag_max_top_k: int = Field(default=10, ge=1, le=50)
    rag_max_context_chars: int = Field(default=16000, ge=500, le=100000)
    rag_max_question_length: int = Field(default=2000, ge=10, le=10000)

    # LangGraph Agentic Repository Investigation (Milestone 5)
    agent_default_max_iterations: int = Field(default=2, ge=1, le=5)
    agent_max_iterations_limit: int = Field(default=3, ge=1, le=10)
    agent_default_top_k_per_query: int = Field(default=5, ge=1, le=20)
    agent_max_top_k_per_query: int = Field(default=10, ge=1, le=25)
    agent_max_queries_per_iteration: int = Field(default=4, ge=1, le=10)
    agent_max_total_evidence_chunks: int = Field(default=16, ge=1, le=50)
    agent_max_context_chars: int = Field(default=20000, ge=1000, le=100000)
    agent_max_question_length: int = Field(default=2000, ge=10, le=10000)
    agent_timeout_seconds: float = Field(default=90.0, ge=5.0, le=300.0)

    # Static Code Intelligence & Architecture Analysis (Milestone 6)
    code_intel_default_page_size: int = Field(default=50, ge=1, le=200)
    code_intel_max_page_size: int = Field(default=200, ge=1, le=500)
    code_intel_default_call_depth: int = Field(default=2, ge=1, le=6)
    code_intel_max_call_depth: int = Field(default=5, ge=1, le=10)
    code_intel_max_call_chains: int = Field(default=20, ge=1, le=100)
    code_intel_max_graph_nodes: int = Field(default=150, ge=10, le=1000)
    code_intel_max_graph_edges: int = Field(default=400, ge=10, le=2500)
    code_intel_max_calls_per_file: int = Field(default=500, ge=10, le=5000)

    # AI Code Review & Security Analysis (Milestone 7)
    review_max_files: int = Field(default=60, ge=1, le=500)
    review_max_context_chars: int = Field(default=16000, ge=1000, le=100000)
    review_max_llm_calls: int = Field(default=3, ge=1, le=10)
    review_max_llm_chunks: int = Field(default=8, ge=1, le=30)
    review_timeout_seconds: float = Field(default=90.0, ge=5.0, le=300.0)
    review_default_page_size: int = Field(default=25, ge=1, le=200)
    review_max_page_size: int = Field(default=100, ge=1, le=500)

    # Database Connection Pooling (Milestone 8.1)
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_pool_timeout: int = Field(default=30, ge=1, le=120)
    db_pool_recycle: int = Field(default=1800, ge=60, le=7200)

    # Durable Background Jobs & Redis (Milestone 8.2)
    redis_url: str | None = None
    job_execution_mode: Literal["durable_inline", "worker"] = "durable_inline"
    worker_max_concurrency: int = Field(default=4, ge=1, le=32)
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.1, le=30.0)
    worker_heartbeat_interval_seconds: float = Field(default=10.0, ge=1.0, le=120.0)
    worker_stale_lock_seconds: float = Field(default=300.0, ge=10.0, le=3600.0)
    job_default_max_retries: int = Field(default=2, ge=0, le=10)
    job_retry_backoff_seconds: float = Field(default=2.0, ge=0.1, le=120.0)

    # Authentication & Access Control (Milestone 8.3)
    auth_required: bool = False
    auth_allow_registration: bool = True
    jwt_secret_key: SecretStr = Field(
        default=SecretStr("dev-only-insecure-secret-change-in-production-32bytes")
    )
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = Field(default=30, ge=5, le=1440)
    jwt_refresh_token_expire_days: int = Field(default=7, ge=1, le=90)

    # API Security, Rate Limiting & Quotas (Milestone 8.4)
    trusted_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["*"]
    )
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=52_428_800)
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = Field(default=120, ge=1, le=10000)
    max_concurrent_investigations: int = Field(default=4, ge=1, le=50)
    max_concurrent_reviews: int = Field(default=3, ge=1, le=50)
    llm_daily_request_quota: int = Field(default=200, ge=1, le=100000)
    llm_daily_token_quota: int = Field(default=500_000, ge=1000, le=100_000_000)

    # Observability & Metrics (Milestone 8.6)
    log_format: Literal["text", "json"] = "text"
    metrics_enabled: bool = True

    # Future milestone settings (optional)
    github_token: SecretStr | None = None

    @field_validator("cors_origins", "trusted_hosts", mode="before")
    @classmethod
    def parse_cors_origins(cls, value: str | list[str]) -> list[str]:
        """Accept either a comma-separated string, JSON array string, or list."""
        if isinstance(value, list):
            return [str(origin).strip() for origin in value if str(origin).strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                parsed = json.loads(stripped)
                if not isinstance(parsed, list):
                    raise ValueError("CORS_ORIGINS JSON value must be a list of origins.")
                return [str(origin).strip() for origin in parsed if str(origin).strip()]
            return [origin.strip() for origin in stripped.split(",") if origin.strip()]
        raise ValueError("Invalid CORS_ORIGINS configuration.")

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        """Validate and normalize standard Python logging level names."""
        normalized = value.strip().upper()
        valid_levels = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}
        if normalized not in valid_levels:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(valid_levels)}.")
        return normalized

    @model_validator(mode="after")
    def validate_production_safety(self) -> "Settings":
        """Enforce authentication, non-default JWT secrets, and CORS safety in production."""
        if self.app_env.lower() == "production":
            if not self.auth_required:
                raise ValueError("Production mode requires AUTH_REQUIRED=true.")
            secret = self.jwt_secret_key.get_secret_value().strip()
            if len(secret) < 32 or "dev-only-insecure" in secret or "change-me" in secret.lower():
                raise ValueError(
                    "Production mode requires a strong custom JWT_SECRET_KEY (>= 32 chars)."
                )
            if "*" in self.cors_origins:
                raise ValueError(
                    "Production mode must not configure wildcard '*' in CORS_ORIGINS."
                )
        return self


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
