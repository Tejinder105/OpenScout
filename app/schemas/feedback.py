from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from app.schemas.agent import AgentModel

Explicit = Literal[
    "helpful",
    "not_helpful",
    "not_interested",
    "too_difficult",
    "too_easy",
    "wrong_technology",
    "already_unavailable",
]
Engagement = Literal["viewed", "opened_on_github", "bookmarked"]
FeedbackType = Explicit | Engagement
ENGAGEMENT_TYPES = {"viewed", "opened_on_github", "bookmarked"}
Reason = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Comment = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=500, pattern=r"^[^\x00]+$"
    ),
]


class FeedbackCreate(AgentModel):
    recommendation_item_id: UUID
    feedback_type: FeedbackType
    reason: Reason | None = None
    comment: Comment | None = None

    @model_validator(mode="after")
    def event_metadata(self):
        if self.feedback_type in ENGAGEMENT_TYPES and (
            self.reason is not None or self.comment is not None
        ):
            raise ValueError("Engagement events do not accept a reason or comment")
        return self


class FeedbackPatch(AgentModel):
    feedback_type: Explicit | None = None
    reason: Reason | None = None
    comment: Comment | None = None

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or (
            "feedback_type" in self.model_fields_set and self.feedback_type is None
        ):
            raise ValueError("Supply feedback fields to update")
        return self


class FeedbackView(AgentModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    recommendation_item_id: UUID
    feedback_type: FeedbackType
    reason: str | None
    comment: str | None
    created_at: datetime
    updated_at: datetime
    issue_title: str | None = None
    issue_url: str | None = None


class FeedbackPage(AgentModel):
    items: list[FeedbackView]
    limit: int
    offset: int
    has_more: bool


class FeedbackReasonCount(AgentModel):
    feedback_type: Explicit
    reason: str | None
    count: int = Field(ge=1)
