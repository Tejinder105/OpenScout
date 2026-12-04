from pydantic import (
    BaseModel,
    Field,
    field_validator,
)

from app.config import settings
from app.schemas.issue import IssueResponse


class SearchRequest(BaseModel):
    keywords: str = Field(
        default="",
        max_length=200,
    )

    language: str | None = Field(
        default=None,
        max_length=40,
    )

    label: str | None = Field(
        default=None,
        max_length=80,
    )

    limit: int = Field(
        default=settings.SEARCH_DEFAULT_LIMIT,
        ge=1,
        le=settings.SEARCH_MAX_LIMIT,
    )

    @field_validator(
        "keywords",
        "language",
        "label",
    )
    @classmethod
    def normalize_search_text(cls, value):

        if value is None:
            return None

        value = " ".join(value.split())

        # Prevent users from injecting GitHub qualifiers
        # into our controlled search parameters.
        if any(char in value for char in ('"', ":", "\\")):
            raise ValueError("Unsupported search characters")

        return value

    def build_query(self) -> str:

        parts = [
            "is:issue",
            "is:open",
            "is:public",
            "no:assignee",
        ]

        if self.language:
            parts.append(f'language:"{self.language}"')

        if self.label:
            parts.append(f'label:"{self.label}"')

        if self.keywords:
            for word in self.keywords.split():
                parts.append(f'"{word}"')

        return " ".join(parts)


class SearchResponse(BaseModel):
    partial: bool = False
    partial_reason: str | None = None
    query: str

    source: str

    count: int

    issues: list[IssueResponse]
