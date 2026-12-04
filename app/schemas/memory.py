from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StringConstraints, model_validator

from app.config import settings
from app.schemas.agent import (
    AgentCandidate,
    AgentModel,
    AgentResponse,
    Language,
    Preference,
    RepositoryName,
    Username,
)
from app.schemas.recommendation import RecommendationResponse
from app.schemas.retrieval import Label

MAX_PREFERENCES = settings.MEMORY_MAX_PREFERENCES_PER_FIELD
Values = Annotated[list[Preference], Field(max_length=MAX_PREFERENCES)]
Languages = Annotated[list[Language], Field(max_length=MAX_PREFERENCES)]
Labels = Annotated[list[Label], Field(max_length=MAX_PREFERENCES)]
Repositories = Annotated[list[RepositoryName], Field(max_length=MAX_PREFERENCES)]
ProfileVersion = Annotated[int, Field(strict=True, ge=1)]
Title = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
DisplayName = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]
Value = list[str] | str | int | None
Operation = Literal["ADD", "REMOVE", "REPLACE", "CLEAR", "NO_CHANGE"]
PreferenceField = Literal[
    "skills",
    "programming_languages",
    "frameworks",
    "experience_level",
    "interests",
    "learning_goals",
    "preferred_contribution_types",
    "preferred_difficulty",
    "required_languages",
    "required_labels",
    "required_repositories",
    "required_conditions",
    "min_stars",
    "excluded_technologies",
    "excluded_contribution_types",
    "excluded_labels",
    "excluded_languages",
    "excluded_repositories",
    "preferred_repositories",
    "additional_preferences",
]


class ProfilePreferences(AgentModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True, strict=True)

    skills: Values = Field(default_factory=list)
    programming_languages: Values = Field(default_factory=list)
    frameworks: Values = Field(default_factory=list)
    experience_level: Preference | None = None
    interests: Values = Field(default_factory=list)
    learning_goals: Values = Field(default_factory=list)
    preferred_contribution_types: Values = Field(default_factory=list)
    preferred_difficulty: Preference | None = None
    required_languages: Languages = Field(default_factory=list)
    required_labels: Labels = Field(default_factory=list)
    required_repositories: Repositories = Field(default_factory=list)
    required_conditions: Values = Field(default_factory=list)
    min_stars: int | None = Field(default=None, ge=0, le=2147483647)
    excluded_technologies: Values = Field(default_factory=list)
    excluded_contribution_types: Values = Field(default_factory=list)
    excluded_labels: Labels = Field(default_factory=list)
    excluded_languages: Languages = Field(default_factory=list)
    excluded_repositories: Repositories = Field(default_factory=list)
    preferred_repositories: Repositories = Field(default_factory=list)
    additional_preferences: Values = Field(default_factory=list)


class ProfileView(ProfilePreferences):
    id: UUID
    user_id: UUID
    profile_version: ProfileVersion
    created_at: datetime
    updated_at: datetime


class PreferenceUpdate(AgentModel):
    field: PreferenceField
    operation: Operation
    value: Value = None
    scope: Literal["temporary", "persistent"] = "persistent"
    evidence: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
        ]
        | None
    ) = None
    clarification_required: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def require_operation_value(self):
        if self.operation in ("CLEAR", "NO_CHANGE"):
            if self.value is not None:
                raise ValueError("This operation does not accept a value")
        elif self.value is None:
            raise ValueError("This operation requires a value")
        return self


class MemoryExtraction(AgentModel):
    updates: list[PreferenceUpdate] = Field(max_length=20)
    clarification_question: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
        ]
        | None
    )


class ProfilePatch(AgentModel):
    profile_version: ProfileVersion
    updates: list[PreferenceUpdate] = Field(min_length=1, max_length=20)


class PreferenceChange(AgentModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    field_name: PreferenceField
    operation: Operation
    previous_value: Value
    new_value: Value


class HistoryEntry(PreferenceChange):
    id: int
    source_message_id: int | None
    profile_version: int
    created_at: datetime


class SignUp(AgentModel):
    github_username: Username | None = None
    display_name: DisplayName | None = None


class GitHubOAuthExchange(AgentModel):
    code: Annotated[
        str,
        StringConstraints(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9_-]+$"),
    ]
    code_verifier: Annotated[
        str,
        StringConstraints(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$"),
    ]


class AccountView(AgentModel):
    id: UUID
    github_username: str | None
    display_name: str | None
    github_verified: bool


class SessionView(AgentModel):
    user_id: UUID
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime


class ConversationCreate(AgentModel):
    title: Title = "New conversation"


class ConversationPatch(AgentModel):
    title: Title | None = None
    is_archived: bool | None = Field(default=None, strict=True)


class ConversationView(AgentModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime
    is_archived: bool


class MessageView(AgentModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: int
    role: Literal["user", "assistant"]
    content: str
    sequence_number: int
    request_id: UUID
    created_at: datetime
    recommendation: RecommendationResponse | None = None
    candidates: list[AgentCandidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    clarification_question: str | None = None


class ConversationSummary(AgentModel):
    summary: str


class ChatResponse(AgentResponse):
    conversation_id: UUID | None = None
    profile_version: int | None = None
    preference_updates: list[PreferenceChange] = Field(default_factory=list)
    recommendation: RecommendationResponse | None = None
