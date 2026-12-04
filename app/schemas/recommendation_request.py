from typing import Annotated

from pydantic import Field, StringConstraints, model_validator

from app.config import settings
from app.schemas.agent import AgentModel
from app.schemas.memory import PreferenceUpdate


class RecommendationRequest(AgentModel):
    query: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, min_length=1, max_length=1000, pattern=r"^[^\x00]+$"
        ),
    ]
    temporary_preferences: list[PreferenceUpdate] = Field(
        default_factory=list, max_length=10
    )
    limit: int = Field(
        default=settings.RECOMMENDATION_DEFAULT_LIMIT,
        strict=True,
        ge=1,
        le=settings.RECOMMENDATION_MAX_LIMIT,
    )
    allow_github_discovery: bool = True

    @model_validator(mode="after")
    def temporary_only(self):
        if any(
            update.scope != "temporary" or update.clarification_required
            for update in self.temporary_preferences
        ):
            raise ValueError(
                "Supply temporary preference operations with no pending clarification"
            )
        return self
