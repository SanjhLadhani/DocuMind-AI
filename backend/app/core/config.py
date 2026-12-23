from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore")

    # Provider
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3-flash-preview"
    gemini_vision_model: str = ""  # defaults to gemini_model
    gemini_thinking_budget: int | None = None
    gemini_rpm_limit: int = 15
    gemini_tpm_limit: int = 1_000_000
    gemini_daily_request_limit: int = 0  # 0 = unlimited
    # comma-separated, tried in order after the primary. Free-tier quotas are per model, so each one adds capacity.
    # (gemini-2.5-flash and -lite are withdrawn for new keys; a model the key cannot use is skipped for 24h automatically.)
    gemini_model_fallbacks: str = "gemini-3.1-flash-lite,gemini-flash-lite-latest,gemini-3.5-flash-lite,gemini-3.6-flash"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    groq_model_fallbacks: str = "openai/gpt-oss-120b,qwen/qwen3.8-27b"  # each Groq model has its own TPM/RPD budget
    groq_rpm_limit: int = 30

    embedding_provider: str = "minilm"  # minilm (local ONNX) | gemini | hash (offline dev/test only)
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dim: int = 384

    # Postgres
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "documind"
    postgres_user: str = "documind"
    postgres_password: str = ""

    # MinIO / S3
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = ""
    minio_secret_key: str = ""
    minio_bucket: str = "documind-artifacts"
    minio_secure: bool = False

    # Chroma
    chroma_host: str = "localhost"
    chroma_port: int = 8001

    # Redis
    redis_cache_url: str = "redis://localhost:6379/0"
    redis_broker_url: str = "redis://localhost:6380/0"

    # API
    api_secret_key: str = ""
    api_auth_enabled: bool = False
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    max_upload_mb: int = 100
    max_pages: int = 800

    # Pipeline
    pipeline_version: str = "p1"
    ocr_dpi: int = 200
    ocr_min_confidence: float = 60.0
    vision_ocr_assist: bool = True  # add a Gemini vision transcript to every scanned page (alongside Tesseract)
    scanned_text_threshold: int = 25
    describe_figures: bool = True
    max_figure_descriptions_per_page: int = 3  # largest figures first; the rest are flagged, not silently skipped
    max_attempts: int = 6
    llm_retry_rounds: int = 2          # extra passes over the provider chain when everything is only briefly unavailable
    llm_retry_max_wait_s: int = 15     # longest single wait between passes
    llm_timeout_s: float = 60.0        # per-request client timeout for Gemini and Groq
    llm_query_timeout_s: float = 25.0  # tighter timeout for question-time calls, so a hung model fails over to the next one quickly
    # If the embedding provider asks us to wait longer than this (e.g. daily quota), index the page for keyword search
    # now, flag it, and backfill vectors later instead of blocking the whole document.
    embed_defer_after_s: int = 900
    lease_seconds: int = 600
    debug_faults: str = ""  # e.g. "embed:5:2" -> stage:page:times (tests only)

    # Retrieval / QA
    retrieval_top_k: int = 12
    answer_cache_ttl: int = 86400
    retrieval_cache_ttl: int = 1800

    @property
    def vision_model(self) -> str:
        return self.gemini_vision_model or self.gemini_model

    @property
    def dsn(self) -> str:
        return (
            f"host={self.postgres_host} port={self.postgres_port} dbname={self.postgres_db} "
            f"user={self.postgres_user} password={self.postgres_password}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
