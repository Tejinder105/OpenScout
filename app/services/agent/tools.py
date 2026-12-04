from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal

import httpx
from pydantic import (
    BaseModel,
    Field,
    StringConstraints,
    model_validator,
)
from sqlalchemy import func, select

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.models import GitHubIssue, Repository
from app.database.retrieval import fetch_candidates
from app.schemas.agent import (
    AgentCandidate,
    AgentModel,
    HardRequirements,
    IssueID,
    Labels,
    Language,
    RepositoryName,
    Username,
)
from app.schemas.retrieval import ConstrainedRetrievalRequest, Mode
from app.services.agent.provider import strict_schema
from app.services.github import GitHubBudgetExceeded, GitHubClient, GitHubRateLimitError
from app.services.retrieval import retrieve_issues
from app.services.synchronization import issue_availability

Stars = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
ResultLimit = Annotated[
    int,
    Field(
        strict=True,
        ge=1,
        le=min(settings.AGENT_TOOL_RESULT_LIMIT, settings.RETRIEVAL_MAX_LIMIT),
    ),
]


class SearchArgs(AgentModel):
    query: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]
    mode: Mode = "hybrid"
    language: Language | None = None
    repository: RepositoryName | None = None
    required_labels: Labels = Field(default_factory=list)
    excluded_labels: Labels = Field(default_factory=list)
    min_stars: Stars | None = None
    limit: ResultLimit | None = None


class IssueArgs(AgentModel):
    issue_id: IssueID


class DetailArgs(IssueArgs):
    refresh_status: bool = Field(default=False, strict=True)


class ProfileArgs(AgentModel):
    username: Username
    repository_limit: Annotated[
        int, Field(strict=True, ge=0, le=settings.AGENT_TOOL_RESULT_LIMIT)
    ] = 0


class RepositoryArgs(AgentModel):
    repository: RepositoryName | None = None
    repository_id: IssueID | None = None
    refresh: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def require_one_locator(self):
        if (self.repository is None) == (self.repository_id is None):
            raise ValueError("Specify a repository name or ID")
        return self


class SearchCandidate(AgentModel):
    issue_id: IssueID
    repository: str
    title: str
    excerpt: str
    labels: list[str]
    language: str | None
    recorded_at: datetime
    state: str
    assigned: bool
    verified_at: datetime | None = None
    semantic_similarity: float | None = None
    keyword_rank: float | None = None
    combined_score: float | None = None


class SearchResult(AgentModel):
    candidates: list[SearchCandidate]
    partial: bool
    partial_reason: str | None
    fallback_triggered: bool
    source: str
    mode: Mode


class Availability(AgentModel):
    issue_id: IssueID
    status: Literal[
        "open_unassigned",
        "unavailable",
        "unknown",
        "inaccessible",
        "verification_failed",
    ]
    checked_at: datetime


class IssueDetails(AgentModel):
    issue: SearchCandidate | None
    availability: Availability | None


class RepositorySummary(AgentModel):
    name: str
    language: str | None
    description: str
    stars: int
    source: Literal["database", "github"]


class RepositoryResult(AgentModel):
    repository: RepositorySummary | None


class ProfileRepository(AgentModel):
    name: str
    language: str | None


class ProfileResult(AgentModel):
    username: Username
    public_repositories: int
    recent_repositories: list[ProfileRepository]
    observed_languages: list[str]
    evidence_note: str


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    arguments: type[BaseModel]
    response: type[BaseModel]
    timeout: float
    handler: Callable[..., Awaitable[BaseModel]]

    def definition(self) -> dict:
        return {
            "type": "function",
            "name": self.name,
            "description": self.description,
            "parameters": strict_schema(self.arguments),
            "strict": True,
        }


def bounded(value: str | None, size: int) -> str:
    return (value or "").strip()[:size]


def issue_summary(
    issue, repository, recorded_at, excerpt_limit: int, **metadata
) -> SearchCandidate:
    return SearchCandidate(
        issue_id=issue.id,
        title=bounded(issue.title, 240),
        excerpt=bounded(issue.body, excerpt_limit),
        repository=repository.full_name,
        language=repository.language,
        labels=[bounded(label, 80) for label in issue.labels[:10]],
        recorded_at=recorded_at,
        state=issue.state,
        assigned=issue.assigned,
        **metadata,
    )


def constrained_request(
    requirements: HardRequirements,
    args: SearchArgs,
) -> ConstrainedRetrievalRequest:
    limits = [
        value for value in (requirements.min_stars, args.min_stars) if value is not None
    ]
    languages = requirements.required_languages
    repositories = requirements.required_repositories
    return ConstrainedRetrievalRequest(
        query=args.query,
        mode=args.mode,
        language=args.language or (languages[0] if len(languages) == 1 else None),
        repository=args.repository
        or (repositories[0] if len(repositories) == 1 else None),
        allowed_languages=languages,
        allowed_repositories=repositories,
        excluded_languages=requirements.excluded_languages,
        excluded_repositories=requirements.excluded_repositories,
        required_labels=list(
            dict.fromkeys(requirements.required_labels + args.required_labels)
        ),
        excluded_labels=list(
            dict.fromkeys(requirements.excluded_labels + args.excluded_labels)
        ),
        min_stars=max(limits, default=None),
        limit=args.limit
        or min(settings.AGENT_TOOL_RESULT_LIMIT, settings.RETRIEVAL_MAX_LIMIT),
        allow_github_discovery=True,
    )


async def search(args: SearchArgs, requirements: HardRequirements) -> SearchResult:
    result = await retrieve_issues(constrained_request(requirements, args))
    return SearchResult(
        candidates=[
            issue_summary(
                row.issue,
                row.repository,
                row.synced_at,
                320,
                semantic_similarity=row.semantic_similarity,
                keyword_rank=row.keyword_rank,
                combined_score=row.combined_score,
            )
            for row in result.results
        ],
        partial=result.partial,
        partial_reason=result.diagnostics.partial_reason,
        fallback_triggered=result.github_fallback_triggered,
        source=result.source,
        mode=result.mode,
    )


async def verify(args: IssueArgs, _requirements: HardRequirements) -> Availability:
    return Availability(
        issue_id=args.issue_id,
        status=await issue_availability(args.issue_id),
        checked_at=datetime.now(UTC),
    )


async def details(args: DetailArgs, requirements: HardRequirements) -> IssueDetails:
    async with AsyncSessionLocal() as session:
        stmt = (
            select(GitHubIssue, Repository)
            .join(Repository, GitHubIssue.repository_id == Repository.id)
            .where(GitHubIssue.id == args.issue_id, Repository.private.is_not(True))
        )
        row = (await session.execute(stmt)).one_or_none()
    if row is None:
        return IssueDetails(issue=None, availability=None)
    issue, repository = row
    availability = None
    if args.refresh_status:
        try:
            availability = await verify(args, requirements)
        except (httpx.HTTPError, GitHubRateLimitError, GitHubBudgetExceeded):
            availability = Availability(
                issue_id=args.issue_id,
                status="verification_failed",
                checked_at=datetime.now(UTC),
            )
        if availability.status == "inaccessible":
            return IssueDetails(issue=None, availability=availability)
    return IssueDetails(
        issue=issue_summary(
            issue,
            repository,
            issue.synced_at,
            1800,
            verified_at=availability.checked_at
            if availability and availability.status == "open_unassigned"
            else None,
        ),
        availability=availability,
    )


async def repository_details(
    args: RepositoryArgs, _requirements: HardRequirements
) -> RepositoryResult:
    condition = (
        Repository.id == args.repository_id
        if args.repository_id is not None
        else func.lower(Repository.full_name) == args.repository.lower()
    )
    async with AsyncSessionLocal() as session:
        repo = await session.scalar(
            select(Repository).where(condition, Repository.private.is_not(True))
        )
    source = "database"
    if repo is None or args.refresh:
        try:
            async with GitHubClient() as github:
                if args.repository_id is not None:
                    repo = await github.get_repository_by_id(args.repository_id)
                else:
                    repo = await github.get_repository(*args.repository.split("/", 1))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):
                return RepositoryResult(repository=None)
            raise
        source = "github"
    return RepositoryResult(
        repository=RepositorySummary(
            name=repo.full_name,
            language=repo.language,
            stars=repo.stars,
            description=bounded(repo.description, 600),
            source=source,
        )
    )


async def profile(args: ProfileArgs, _requirements: HardRequirements) -> ProfileResult:
    async with GitHubClient() as github:
        data = await github.get_public_profile(args.username)
        repos = (
            await github.get_public_repositories(args.username, args.repository_limit)
            if args.repository_limit
            else []
        )
    entries = [
        ProfileRepository(
            name=bounded(row["name"], 100),
            language=bounded(row.get("language"), 100) or None,
        )
        for row in repos
    ]
    return ProfileResult(
        username=data["login"],
        public_repositories=data["public_repos"],
        recent_repositories=entries,
        observed_languages=list(
            dict.fromkeys(row.language for row in entries if row.language)
        ),
        evidence_note="Languages observed in sampled public repositories suggest possible familiarity.",
    )


async def resolve_candidates(
    ids: list[int],
    requirements: HardRequirements,
    availability: dict[int, Availability],
) -> list[AgentCandidate]:
    request = constrained_request(
        requirements, SearchArgs(query="candidate validation")
    )
    async with AsyncSessionLocal() as session:
        rows = await fetch_candidates(session, request, ids)
    candidates = []
    for issue_id in ids:
        if issue_id not in rows:
            continue
        live = availability.get(issue_id)
        if live and live.status in {"unavailable", "inaccessible"}:
            continue
        issue, repo = rows[issue_id]
        verified = live is not None and live.status == "open_unassigned"
        candidates.append(
            AgentCandidate(
                issue_id=issue.id,
                title=issue.title,
                repository=repo.full_name,
                url=issue.html_url,
                language=repo.language,
                labels=issue.labels,
                availability="verified_open_unassigned"
                if verified
                else "stored_open_unassigned",
                verified_at=live.checked_at if verified else None,
            )
        )
    return candidates


TOOLS = {
    tool.name: tool
    for tool in (
        Tool(
            "search_issues",
            "Find open, unassigned issues via local-first semantic, keyword, or hybrid retrieval.",
            SearchArgs,
            SearchResult,
            settings.RETRIEVAL_TIMEOUT_SECONDS + 1,
            search,
        ),
        Tool(
            "get_issue_details",
            "Read a stored issue using its numeric GitHub database ID; optionally refresh its status.",
            DetailArgs,
            IssueDetails,
            12,
            details,
        ),
        Tool(
            "get_github_profile",
            "Read public GitHub profile and optionally a small sample of public repositories.",
            ProfileArgs,
            ProfileResult,
            12,
            profile,
        ),
        Tool(
            "get_repository_details",
            "Read repository metadata by owner/name or numeric ID; optionally refresh.",
            RepositoryArgs,
            RepositoryResult,
            12,
            repository_details,
        ),
        Tool(
            "verify_issue_availability",
            "Check GitHub for the current state and assignment of a stored issue ID.",
            IssueArgs,
            Availability,
            12,
            verify,
        ),
    )
}
