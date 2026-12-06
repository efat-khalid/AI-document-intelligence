"""Application settings, loaded from environment variables / .env file."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Core
    app_name: str = "AI Document Intelligence"
    database_url: str = "postgresql+psycopg2://docintel:docintel@localhost:5432/docintel"
    redis_url: str = "redis://localhost:6379/0"
    storage_dir: str = "./storage"
    api_key: str = "dev-api-key"          # sent by clients in the X-API-Key header
    cors_origins: str = "http://localhost:3000"

    # Upload limits
    max_upload_mb: int = 200
    max_files_per_request: int = 50

    # Processing
    pdf_batch_pages: int = 25             # pages per parallel batch task for big PDFs
    ocr_dpi: int = 300
    ocr_lang: str = "eng"
    min_text_chars_per_page: int = 25     # below this a PDF page is treated as scanned
    ocr_low_confidence: float = 60.0      # Tesseract mean confidence threshold
    celery_eager: bool = False            # run tasks inline (tests / no-worker mode)

    # LLM
    llm_provider: str = "heuristic"       # anthropic | openai | gemini | ollama | heuristic
    llm_model: str = ""                   # empty -> provider default
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"   # any OpenAI-compatible API (Groq, OpenRouter...)
    gemini_api_key: str = ""
    ollama_url: str = "http://localhost:11434"
    llm_timeout_s: int = 120
    llm_max_chars: int = 24000            # text budget per extraction call
    llm_concurrency: int = 8              # parallel LLM calls per document (multi-invoice PDFs)
    llm_rpm: int = 0                      # client-side requests-per-minute cap (free tiers); 0 = no cap

    # Embeddings / search
    embedding_provider: str = "hash"      # fastembed | hash
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    embedding_threads: int = 1

    # Validation
    amount_tolerance: str = "0.02"
    review_confidence_threshold: float = 0.7


@lru_cache
def get_settings() -> Settings:
    return Settings()
