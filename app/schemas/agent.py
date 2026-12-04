from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.config import settings
from app.schemas.errors import ErrorInfo
from app.schemas.retrieval import Label

Username = Annotated[
    str,
    StringConstraints(max_length=39, pattern=r"^[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*$"),
]
IssueID = Annotated[int, Field(strict=True, ge=1, le=2**63 - 1)]


def validate_repository_path(value: str) -> str:
    owner, name = value.split("/", 1)
    if len(owner) > 39 or name in {".", ".."}:
        raise ValueError("Invalid GitHub repository name")
    return value


RepositoryName = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*/[a-zA-Z0-9_.-]{1,100}$",
        max_length=140,
    ),
    AfterValidator(validate_repository_path),
]
Language = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[^\x00-\x1f]+$"
    ),
]
Labels = Annotated[list[Label], Field(max_length=10)]
AgentPreferenceLimit = max(10, settings.MEMORY_MAX_PREFERENCES_PER_FIELD)
Languages = Annotated[list[Language], Field(max_length=AgentPreferenceLimit)]
HardLabels = Annotated[list[Label], Field(max_length=AgentPreferenceLimit)]
Preference = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]
Preferences = Annotated[list[Preference], Field(max_length=AgentPreferenceLimit)]
RepositoryNames = Annotated[
    list[RepositoryName], Field(max_length=AgentPreferenceLimit)
]
Message = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
Status = Literal["results", "clarification", "no_results", "partial", "error"]


class AgentModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class HardRequirements(AgentModel):
    required_languages: Languages = Field(default_factory=list)
    required_repositories: RepositoryNames = Field(default_factory=list)
    required_labels: HardLabels = Field(default_factory=list)
    excluded_languages: Languages = Field(default_factory=list)
    excluded_repositories: RepositoryNames = Field(default_factory=list)
    excluded_labels: HardLabels = Field(default_factory=list)
    min_stars: int | None = Field(default=None, strict=True, ge=0, le=2147483647)
    required_conditions: Preferences = Field(default_factory=list)
    excluded_technologies: Preferences = Field(default_factory=list)
    excluded_contribution_types: Preferences = Field(default_factory=list)

    @property
    def has_semantic_constraints(self) -> bool:
        return bool(
            self.required_conditions
            or self.excluded_technologies
            or self.excluded_contribution_types
        )


class DeveloperPreferences(AgentModel):
    programming_languages: Preferences = Field(default_factory=list)
    technical_skills: Preferences = Field(default_factory=list)
    frameworks_and_tools: Preferences = Field(default_factory=list)
    desired_contribution_skills: Preferences = Field(default_factory=list)
    areas_of_interest: Preferences = Field(default_factory=list)
    experience_level: Preference | None = None
    preferred_contribution_types: Preferences = Field(default_factory=list)
    preferred_difficulty: Preference | None = None
    preferred_repositories: RepositoryNames = Field(default_factory=list)
    additional_preferences: Preferences = Field(default_factory=list)
    hard_requirements: HardRequirements = Field(default_factory=HardRequirements)


class PreferenceExtraction(AgentModel):
    preferences: DeveloperPreferences
    clarification_question: Annotated[str, Field(min_length=1, max_length=300)] | None


class ConversationMessage(AgentModel):
    role: Literal["user", "assistant"]
    content: Message


class AgentRequest(AgentModel):
    message: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True,
            min_length=1,
            max_length=settings.MEMORY_MESSAGE_MAX_LENGTH,
        ),
    ]
    github_username: Username | None = None
    conversation: list[ConversationMessage] = Field(default_factory=list, max_length=8)
    conversation_id: UUID | None = None

    @model_validator(mode="after")
    def validate_conversation_size(self):
        if (
            self.conversation
            and len(self.message) + sum(len(item.content) for item in self.conversation)
            > 8000
        ):
            raise ValueError("Request conversation is too long")
        return self


class AgentDecision(AgentModel):
    status: Status
    candidate_ids: list[IssueID] = Field(max_length=20)
    clarification_question: Annotated[str, Field(min_length=1, max_length=300)] | None

    @model_validator(mode="after")
    def validate_decision(self):
        if self.candidate_ids and self.status not in ("results", "partial"):
            raise ValueError("This status cannot include candidates")
        if (self.clarification_question is not None) != (
            self.status == "clarification"
        ):
            raise ValueError("Only clarification decisions must include a question")
        return self


class AgentCandidate(AgentModel):
    issue_id: IssueID
    title: str
    repository: str
    url: str
    language: str | None
    labels: list[str]
    availability: Literal["stored_open_unassigned", "verified_open_unassigned"]
    verified_at: datetime | None = None


class AgentResponse(AgentModel):
    error: ErrorInfo | None = None
    status: Status
    message: str
    preferences: DeveloperPreferences
    candidate_ids: list[IssueID] = Field(default_factory=list, max_length=20)
    candidates: list[AgentCandidate] = Field(default_factory=list, max_length=20)
    clarification_question: str | None = None
    partial: bool = False
    warnings: list[str] = Field(default_factory=list)
    request_id: str
    processing_ms: float
