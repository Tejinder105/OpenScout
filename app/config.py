from functools import lru_cache

from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    SettingsConfigDict,
)

EMBEDDING_DIMENSION = 384
EMBEDDING_PREPROCESSING_VERSION = "v1"


class Settings(BaseSettings):
    APP_NAME: str = "OpenScout AI"

    DATABASE_URL: str

    GITHUB_TOKEN: str = ""
    GITHUB_API_URL: str = "https://api.github.com"

    SEARCH_CACHE_TTL_HOURS: int = Field(default=6, ge=1)

    SEARCH_DEFAULT_LIMIT: int = Field(default=100, ge=1, le=200)

    SEARCH_MAX_LIMIT: int = Field(default=200, ge=1, le=200)

    SYNC_INTERVAL_HOURS: int = Field(default=24, ge=1)

    SYNC_OVERLAP_MINUTES: int = Field(default=5, ge=1)

    SYNC_MAX_PAGES: int = Field(default=50, ge=1)

    UNUSED_ISSUE_RETENTION_DAYS: int = Field(default=30, ge=1)

    CLOSED_ISSUE_RETENTION_DAYS: int = Field(default=30, ge=1)

    EMBEDDING_MODEL: str = "sentence-transformers/all-MiniLM-L6-v2"
    EMBEDDING_MODEL_REVISION: str = Field(
        default="1110a243fdf4706b3f48f1d95db1a4f5529b4d41",
        pattern=r"^[0-9a-f]{40}$",
    )
    EMBEDDING_DEVICE: str = "cpu"
    EMBEDDING_INFERENCE_BATCH_SIZE: int = Field(default=32, ge=1)
    EMBEDDING_DB_BATCH_SIZE: int = Field(default=100, ge=1)
    EMBEDDING_CONCURRENCY: int = Field(default=1, ge=1, le=8)

    RETRIEVAL_DEFAULT_LIMIT: int = Field(default=20, ge=1, le=50)
    RETRIEVAL_MAX_LIMIT: int = Field(default=50, ge=1, le=50)
    RETRIEVAL_VECTOR_CANDIDATES: int = Field(default=100, ge=1, le=1000)
    RETRIEVAL_KEYWORD_CANDIDATES: int = Field(default=100, ge=1, le=1000)
    RETRIEVAL_RRF_K: int = Field(default=60, ge=1)
    RETRIEVAL_MIN_SIMILARITY: float = Field(default=0.35, ge=-1, le=1)
    RETRIEVAL_MIN_LOCAL_CANDIDATES: int = Field(default=10, ge=1, le=50)
    RETRIEVAL_FRESH_HOURS: int = Field(default=72, ge=1)
    RETRIEVAL_MIN_VECTOR_FRACTION: float = Field(default=0.5, ge=0, le=1)
    RETRIEVAL_COVERAGE_SIMILARITY: float = Field(default=0.40, ge=-1, le=1)
    RETRIEVAL_GITHUB_ENABLED: bool = True
    RETRIEVAL_DISCOVERY_LIMIT: int = Field(default=100, ge=1, le=100)
    RETRIEVAL_DISCOVERY_ATTEMPTS: int = Field(default=1, ge=0, le=1)
    RETRIEVAL_DISCOVERY_EMBED_LIMIT: int = Field(default=10, ge=0, le=100)
    RETRIEVAL_TIMEOUT_SECONDS: float = Field(default=20, gt=0, le=120)
    RETRIEVAL_HNSW_ENABLED: bool = False
    RETRIEVAL_HNSW_EF_SEARCH: int = Field(default=120, ge=1, le=1000)
    RETRIEVAL_HNSW_ITERATIVE: bool = True
    RETRIEVAL_HNSW_MAX_SCAN_TUPLES: int = Field(default=20000, ge=1)

    @property
    def embedding_model_identity(self) -> str:
        return (
            f"{self.EMBEDDING_MODEL}@{self.EMBEDDING_MODEL_REVISION}"
            f":{EMBEDDING_PREPROCESSING_VERSION}"
        )

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
