import re
from datetime import datetime

from app.config import settings
from app.schemas.agent import HardRequirements
from app.schemas.recommendation import (
    CandidateEvaluation,
    MatchExplanation,
    RankingScores,
)
from app.schemas.retrieval import RetrievedIssue

NEUTRAL = 50.0
DIMENSIONS = {
    "skill_compatibility": "skills",
    "interest_alignment": "interests",
    "learning_value": "learning",
    "difficulty_suitability": "difficulty",
}
REASONS = {
    "skills": "The cited task details indicate a fit with your existing skills.",
    "intent": "The cited issue details relate to your current request.",
    "interests": "The cited issue details may relate to your stated interests.",
    "learning": "The cited task details suggest skills you could practice.",
    "difficulty": "The cited scope informs the estimated difficulty.",
}


def contains_term(text: str, value: str) -> bool:
    return bool(
        re.search(rf"(?<!\w){re.escape(value.casefold())}(?!\w)", text.casefold())
    )


def eligible(candidate: RetrievedIssue, hard: HardRequirements) -> bool:
    issue, repo = candidate.issue, candidate.repository
    if (
        issue.state != "open"
        or issue.assigned
        or issue.locked
        or repo.private
        or repo.archived
        or repo.has_issues is False
        or (hard.min_stars is not None and repo.stars < hard.min_stars)
    ):
        return False
    for value, allowed, excluded in (
        (repo.language, hard.required_languages, hard.excluded_languages),
        (repo.full_name, hard.required_repositories, hard.excluded_repositories),
    ):
        if value is None:
            if allowed or excluded:
                return False
            continue
        if (
            allowed and value.casefold() not in {item.casefold() for item in allowed}
        ) or (value.casefold() in {item.casefold() for item in excluded}):
            return False
    labels = {label.casefold() for label in issue.labels}
    if not {label.casefold() for label in hard.required_labels} <= labels:
        return False
    if labels.intersection(label.casefold() for label in hard.excluded_labels):
        return False
    # A strict semantic condition must have an explicit metadata attestation.
    # Occurrences in untrusted prose and absence of a term cannot establish compliance.
    required = [condition.casefold() for condition in hard.required_conditions]
    excluded = [
        f"no {term.casefold()}"
        for term in hard.excluded_technologies + hard.excluded_contribution_types
    ]
    if not set(required + excluded) <= labels:
        return False
    return not any(
        term.casefold() in labels
        or contains_term(issue.title, term)
        or contains_term(issue.body, term)
        or (repo.language or "").casefold() == term.casefold()
        for term in hard.excluded_technologies + hard.excluded_contribution_types
    )


def activity_score(value: datetime, now: datetime) -> float:
    days = max(0, (now - value).total_seconds() / 86400)
    return round(100 / (1 + days / 90), 2)


def rank_scores(
    candidate: RetrievedIssue, evaluation: CandidateEvaluation, now: datetime
) -> tuple[RankingScores, list[str]]:
    repo, issue = candidate.repository, candidate.issue
    values = {}
    doubts = list(evaluation.uncertainties)
    for name, dimension in DIMENSIONS.items():
        score = getattr(evaluation.scores, name)
        if dimension == "difficulty" and evaluation.estimated_difficulty == "unknown":
            score = None
        values[name] = NEUTRAL if score is None else score
        if score is None:
            doubts.append(dimension)

    health = [
        NEUTRAL if repo.archived is None else (0 if repo.archived else 100),
        NEUTRAL if repo.has_issues is None else (100 if repo.has_issues else 0),
        activity_score(repo.pushed_at, now) if repo.pushed_at else NEUTRAL,
    ]
    if (
        repo.archived is None
        or repo.private is None
        or repo.has_issues is None
        or repo.pushed_at is None
    ):
        doubts.append("Some repository health or visibility metadata was unavailable.")
    values["repository_health"] = (
        0 if repo.archived or repo.has_issues is False else sum(health) / len(health)
    )
    values["issue_freshness"] = (
        activity_score(issue.updated_at, now) if issue.updated_at else NEUTRAL
    )
    if not issue.updated_at:
        doubts.append("Issue activity date was unavailable.")
    return RankingScores(**values), list(dict.fromkeys(doubts))


def weighted_score(scores: RankingScores) -> float:
    values = scores.model_dump()
    return round(
        sum(
            values[name] * weight
            for name, weight in settings.recommendation_weights.items()
        ),
        2,
    )


def explain(
    evaluation: CandidateEvaluation, uncertainties: list[str]
) -> MatchExplanation:
    return MatchExplanation(
        reasons=[REASONS[item] for item in dict.fromkeys(evaluation.match_reasons)]
        or ["The issue provides limited evidence for a personalized match."],
        evidence=evaluation.evidence,
        uncertainties=[
            f"Evidence about {item} is limited."
            if item in {*DIMENSIONS.values(), "scope"}
            else item
            for item in uncertainties
        ],
    )
