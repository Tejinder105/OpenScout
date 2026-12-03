from functools import lru_cache

from pydantic import Field
from pydantic_settings import (
    BaseSettings,
    SettingsConfigDict,
)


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

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
