from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from app.schemas.agent import AgentModel, IssueID
from app.schemas.issue import RepositoryData

Score = Annotated[float, Field(strict=True, ge=0, le=100, allow_inf_nan=False)]
Difficulty = Literal["beginner", "intermediate", "advanced", "unknown"]
RankingMethod = Literal["personalized_llm", "hybrid_retrieval"]
Status = Literal[
    "verified_open_unassigned",
    "closed",
    "assigned",
    "locked",
    "not_found_or_inaccessible",
    "ineligible",
    "verification_failed",
]
ShortText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class PersonalScores(AgentModel):
    skill_compatibility: Score | None
    interest_alignment: Score | None
    learning_value: Score | None
    difficulty_suitability: Score | None


class RankingScores(AgentModel):
    skill_compatibility: Score
    interest_alignment: Score
    learning_value: Score
    difficulty_suitability: Score
    repository_health: Score
    issue_freshness: Score


class Evidence(AgentModel):
    source: Literal["title", "body", "label"]
    excerpt: ShortText


class CandidateEvaluation(AgentModel):
    issue_id: IssueID
    scores: PersonalScores
    estimated_difficulty: Difficulty
    matching_skills: list[ShortText] = Field(max_length=3)
    potential_missing_skills: list[ShortText] = Field(max_length=3)
    match_reasons: list[
        Literal["skills", "intent", "interests", "learning", "difficulty"]
    ] = Field(max_length=5)
    learning_opportunities: list[ShortText] = Field(max_length=3)
    evidence: list[Evidence] = Field(min_length=1, max_length=3)
    uncertainties: list[
        Literal["skills", "interests", "learning", "difficulty", "scope"]
    ] = Field(max_length=5)
    potential_hard_constraint_conflicts: list[ShortText] = Field(max_length=5)


class EvaluationBatch(AgentModel):
    evaluations: list[CandidateEvaluation] = Field(min_length=1, max_length=50)


class MatchExplanation(AgentModel):
    reasons: list[str]
    evidence: list[Evidence]
    uncertainties: list[str]


class AvailabilityVerification(AgentModel):
    status: Status
    checked_at: datetime
    source: Literal["github", "cache", "failed"]


class Recommendation(AgentModel):
    recommendation_item_id: UUID | None = None
    issue_content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    issue_id: IssueID
    number: int = Field(ge=1)
    title: str
    url: str
    repository: RepositoryData
    labels: list[str]
    overall_match_score: Score | None = None
    scores: RankingScores | None = None
    explanation: MatchExplanation | None = None
    matching_skills: list[str] = Field(default_factory=list)
    potential_missing_skills: list[str] = Field(default_factory=list)
    learning_opportunities: list[str] = Field(default_factory=list)
    estimated_difficulty: Difficulty = "unknown"
    availability: AvailabilityVerification
    ranking_method: RankingMethod
    hybrid_rank: int = Field(ge=1)
    rrf_score: float | None = None

    @model_validator(mode="after")
    def validate_ranking(self):
        personal = self.ranking_method == "personalized_llm"
        fields = (self.overall_match_score, self.scores, self.explanation)
        if any((value is not None) != personal for value in fields):
            raise ValueError("Ranking fields must match the ranking method")
        if self.availability.status != "verified_open_unassigned":
            raise ValueError("Recommendations must be verified")
        return self


class RecommendationResponse(AgentModel):
    recommendation_run_id: UUID | None = None
    request_id: str
    recommendations: list[Recommendation] = Field(max_length=20)
    ranking_method: RankingMethod
    partial: bool
    limitations: list[str]
    processing_ms: float
