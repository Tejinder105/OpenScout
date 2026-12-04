from functools import lru_cache
from math import isclose
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    SettingsConfigDict,
)

EMBEDDING_DIMENSION = 384
EMBEDDING_PREPROCESSING_VERSION = "v1"


class Settings(BaseSettings):
    APP_NAME: str = "OpenScout AI"

    DATABASE_URL: str
    DATABASE_POOL_SIZE: int = Field(default=5, ge=1)
    DATABASE_MAX_OVERFLOW: int = Field(default=5, ge=0)
    DEV_SESSION_CREATION_ENABLED: bool = True
    ANONYMOUS_AGENT_ENABLED: bool = True
    CATALOG_AUTH_REQUIRED: bool = False
    GITHUB_OAUTH_CLIENT_ID: str = ""
    GITHUB_OAUTH_CLIENT_SECRET: SecretStr = SecretStr("")
    GITHUB_OAUTH_CALLBACK_URL: str = ""
    GITHUB_OAUTH_ALLOWED_IDS: str = ""

    @field_validator("DATABASE_URL")
    @classmethod
    def async_database_url(cls, value: str) -> str:
        scheme, separator, address = value.partition("://")
        if separator and scheme in {"postgres", "postgresql"}:
            return "postgresql+asyncpg://" + address
        return value

    GITHUB_TOKEN: str = ""
    GITHUB_API_URL: str = "https://api.github.com"

    SEARCH_CACHE_TTL_HOURS: int = Field(default=6, ge=1)

    SEARCH_DEFAULT_LIMIT: int = Field(default=100, ge=1, le=200)

    SEARCH_MAX_LIMIT: int = Field(default=200, ge=1, le=200)
    SEARCH_MAX_GITHUB_REQUESTS: int = Field(default=64, ge=1, le=200)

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
    RETRIEVAL_EMBED_FIRST: bool = True
    RETRIEVAL_HNSW_ENABLED: bool = False
    RETRIEVAL_HNSW_EF_SEARCH: int = Field(default=120, ge=1, le=1000)
    RETRIEVAL_HNSW_ITERATIVE: bool = True
    RETRIEVAL_HNSW_MAX_SCAN_TUPLES: int = Field(default=20000, ge=1)

    AGENT_PROVIDER: Literal["gemini", "openrouter"] = "gemini"
    GEMINI_API_KEY: SecretStr = SecretStr("")
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    OPENROUTER_API_KEY: SecretStr = SecretStr("")
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    AGENT_MODEL: str = "baidu/ernie-5.5-flash-preview:free"
    AGENT_MAX_STEPS: int = Field(default=5, ge=1, le=20)
    AGENT_MAX_TOOL_CALLS: int = Field(default=8, ge=0, le=32)
    AGENT_MAX_LLM_REQUESTS: int = Field(default=12, ge=1, le=50)
    AGENT_MAX_SEARCH_CALLS: int = Field(default=2, ge=0, le=10)
    AGENT_TIMEOUT_SECONDS: float = Field(default=60, gt=0, le=180)
    AGENT_MAX_OUTPUT_TOKENS: int = Field(default=2000, ge=128, le=8192)
    AGENT_TOOL_RESULT_LIMIT: int = Field(default=10, ge=1, le=20)
    AGENT_MAX_GITHUB_REQUESTS: int = Field(default=24, ge=0, le=100)
    AGENT_TOOL_OUTPUT_CHARS: int = Field(default=12000, ge=1024, le=50000)

    RECOMMENDATION_DEFAULT_LIMIT: int = Field(default=10, ge=1, le=20)
    RECOMMENDATION_MAX_LIMIT: int = Field(default=20, ge=1, le=20)
    RECOMMENDATION_RETRIEVAL_LIMIT: int = Field(default=50, ge=1, le=50)
    RERANK_CANDIDATE_LIMIT: int = Field(default=20, ge=1, le=50)
    RERANK_BATCH_SIZE: int = Field(default=20, ge=1, le=50)
    RERANK_MAX_LLM_CALLS: int = Field(default=2, ge=1, le=5)
    RERANK_MODEL: str = Field(default="openai/gpt-4.1-mini", min_length=1)
    RERANK_MAX_OUTPUT_TOKENS: int = Field(default=4000, ge=256, le=16000)
    VERIFICATION_MAX_CANDIDATES: int = Field(default=15, ge=1, le=50)
    VERIFICATION_CACHE_TTL_SECONDS: int = Field(default=300, ge=1)
    RECOMMENDATION_TIMEOUT_SECONDS: float = Field(default=60, gt=0, le=180)
    FEEDBACK_PERSONALIZATION_ENABLED: bool = False
    FEEDBACK_RETENTION_DAYS: int = Field(default=365, ge=1)
    EXPENSIVE_REQUESTS_PER_MINUTE: int = Field(default=60, ge=1, le=10000)
    EXPENSIVE_REQUESTS_IN_FLIGHT: int = Field(default=32, ge=1, le=1000)
    RANK_WEIGHT_SKILL_COMPATIBILITY: float = Field(default=0.30, ge=0, le=1)
    RANK_WEIGHT_INTEREST_ALIGNMENT: float = Field(default=0.25, ge=0, le=1)
    RANK_WEIGHT_LEARNING_VALUE: float = Field(default=0.20, ge=0, le=1)
    RANK_WEIGHT_DIFFICULTY_SUITABILITY: float = Field(default=0.15, ge=0, le=1)
    RANK_WEIGHT_REPOSITORY_HEALTH: float = Field(default=0.05, ge=0, le=1)
    RANK_WEIGHT_ISSUE_FRESHNESS: float = Field(default=0.05, ge=0, le=1)

    @property
    def recommendation_weights(self) -> dict[str, float]:
        return {
            "skill_compatibility": self.RANK_WEIGHT_SKILL_COMPATIBILITY,
            "interest_alignment": self.RANK_WEIGHT_INTEREST_ALIGNMENT,
            "learning_value": self.RANK_WEIGHT_LEARNING_VALUE,
            "difficulty_suitability": self.RANK_WEIGHT_DIFFICULTY_SUITABILITY,
            "repository_health": self.RANK_WEIGHT_REPOSITORY_HEALTH,
            "issue_freshness": self.RANK_WEIGHT_ISSUE_FRESHNESS,
        }

    @model_validator(mode="after")
    def recommendation_settings(self):
        if not isclose(sum(self.recommendation_weights.values()), 1, abs_tol=1e-9):
            raise ValueError("Recommendation ranking weights must sum to 1")
        if not (
            self.RECOMMENDATION_DEFAULT_LIMIT
            <= self.RECOMMENDATION_MAX_LIMIT
            <= min(
                self.RERANK_CANDIDATE_LIMIT,
                self.RECOMMENDATION_RETRIEVAL_LIMIT,
                self.RETRIEVAL_MAX_LIMIT,
            )
        ):
            raise ValueError("Recommendation limits must fit within candidate limits")
        if self.VERIFICATION_MAX_CANDIDATES > self.RECOMMENDATION_RETRIEVAL_LIMIT:
            raise ValueError("Verification budget must fit within retrieval limit")
        return self

    MEMORY_ENABLED: bool = True
    MEMORY_RECENT_MESSAGES_LIMIT: int = Field(default=12, ge=1, le=50)
    MEMORY_MAX_CONTEXT_TOKENS: int = Field(default=4000, ge=512, le=32000)
    MEMORY_SUMMARY_ENABLED: bool = True
    MEMORY_SUMMARY_TRIGGER_MESSAGES: int = Field(default=20, ge=2, le=200)
    MEMORY_MAX_SUMMARY_TOKENS: int = Field(default=500, ge=64, le=2000)
    MEMORY_MAX_PREFERENCES_PER_FIELD: int = Field(default=30, ge=1, le=100)
    MEMORY_UPDATE_MAX_RETRIES: int = Field(default=1, ge=0, le=3)
    MEMORY_MESSAGE_MAX_LENGTH: int = Field(default=8000, ge=1, le=16000)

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
