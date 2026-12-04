from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.config import settings
from app.schemas.issue import IssueResponse, RepositoryData

Mode = Literal["semantic", "keyword", "hybrid"]
Label = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$"
    ),
]
DiscoveryKeyword = Annotated[
    str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_+.#-]{0,39}$")
]


class RetrievalRequest(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    language: (
        Annotated[
            str,
            StringConstraints(
                strip_whitespace=True,
                min_length=1,
                max_length=40,
                pattern=r"^[^\x00-\x1f]+$",
            ),
        ]
        | None
    ) = None
    required_labels: list[Label] = Field(default_factory=list, max_length=10)
    excluded_labels: list[Label] = Field(default_factory=list, max_length=10)
    repository: str | None = Field(
        default=None,
        max_length=140,
        pattern=r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}$",
    )
    min_stars: int | None = Field(default=None, ge=0, le=2147483647)
    limit: int = Field(
        default=min(settings.RETRIEVAL_DEFAULT_LIMIT, settings.RETRIEVAL_MAX_LIMIT),
        ge=1,
        le=settings.RETRIEVAL_MAX_LIMIT,
    )
    mode: Mode = "hybrid"
    allow_github_discovery: bool = False
    discovery_keywords: list[DiscoveryKeyword] = Field(
        default_factory=list, max_length=5
    )

    @field_validator("query")
    @classmethod
    def validate_query(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError(
                "Query must contain text and cannot contain NUL characters"
            )
        return value


class ConstrainedRetrievalRequest(RetrievalRequest):
    for_recommendations: bool = False
    feedback_user_id: UUID | None = None
    keyword_query: str | None = None
    required_labels: list[Label] = Field(
        default_factory=list,
        max_length=max(10, settings.MEMORY_MAX_PREFERENCES_PER_FIELD) + 10,
    )
    excluded_labels: list[Label] = Field(
        default_factory=list,
        max_length=max(10, settings.MEMORY_MAX_PREFERENCES_PER_FIELD) + 10,
    )
    allowed_languages: list[str] = Field(default_factory=list)
    allowed_repositories: list[str] = Field(default_factory=list)
    excluded_languages: list[str] = Field(default_factory=list)
    excluded_repositories: list[str] = Field(default_factory=list)


class RetrievalRepository(RepositoryData):
    synced_at: datetime
    last_synced_at: datetime | None


class RetrievedIssue(BaseModel):
    issue: IssueResponse
    repository: RetrievalRepository
    synced_at: datetime
    semantic_similarity: float | None = None
    keyword_rank: float | None = None
    combined_score: float | None = None


class RetrievalDiagnostics(BaseModel):
    local_sufficient: bool
    semantic_candidates: int
    keyword_candidates: int
    fresh_candidates: int
    vector_strategy: Literal["none", "exact", "hnsw", "exact_fallback"]
    partial_reason: str | None = None


class RetrievalResponse(BaseModel):
    query: str
    mode: Mode
    count: int
    source: Literal["local", "local_plus_github", "github_discovery"]
    processing_ms: float
    github_fallback_triggered: bool
    partial: bool
    results: list[RetrievedIssue]
    diagnostics: RetrievalDiagnostics
