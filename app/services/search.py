import re
from collections import defaultdict
from urllib.parse import urlsplit

from app.database.connection import AsyncSessionLocal
from app.database.models import GitHubIssue
from app.database.repository import (
    get_issues_by_ids,
    mark_issues_accessed,
    upsert_issues,
    upsert_repository,
)
from app.database.retrieval import fetch_candidates
from app.schemas.issue import IssueData, IssueResponse, RepositoryData
from app.schemas.retrieval import ConstrainedRetrievalRequest, RetrievalRequest
from app.schemas.search import SearchRequest, SearchResponse
from app.services.cache import get_cached_search, save_cached_search
from app.services.github import GitHubClient, normalize_issue
from app.utils.hashing import generate_cache_key


def extract_repository_name(repository_url: str) -> str:
    url = urlsplit(repository_url)
    parts = url.path.split("/")
    if (
        url.scheme != "https"
        or url.netloc != "api.github.com"
        or len(parts) != 4
        or parts[1] != "repos"
        or not all(parts[2:])
    ):
        raise RuntimeError("Unexpected repository URL in GitHub search")

    return "/".join(parts[2:]).lower()


def discovery_query(request: SearchRequest, filters: RetrievalRequest) -> str:
    parts = [request.build_query()]
    if filters.repository:
        parts.append(f"repo:{filters.repository.lower()}")
    if filters.language and re.fullmatch(r"[\w .#+-]+", filters.language):
        parts.append(f'language:"{filters.language}"')
    for prefix, labels in (
        ("label:", filters.required_labels),
        ("-label:", filters.excluded_labels),
    ):
        for label in sorted(set(labels)):
            if not any(char in label for char in ('"', "\\", ":")):
                qualifier = f'{prefix}"{label}"'
                if len(" ".join([*parts, qualifier])) <= 256:
                    parts.append(qualifier)
    return " ".join(parts)


def _matches_discovery(
    issue: IssueData, repo: RepositoryData, filters: RetrievalRequest
) -> bool:
    if isinstance(filters, ConstrainedRetrievalRequest):
        for value, allowed, excluded in (
            (
                repo.language or "",
                filters.allowed_languages,
                filters.excluded_languages,
            ),
            (
                repo.full_name,
                filters.allowed_repositories,
                filters.excluded_repositories,
            ),
        ):
            if excluded and not value:
                return False
            value = value.lower()
            if (
                allowed and value not in [item.lower() for item in allowed]
            ) or value in [item.lower() for item in excluded]:
                return False
    return (
        issue.state == "open"
        and not issue.assigned
        and (
            not filters.language
            or (repo.language or "").lower() == filters.language.lower()
        )
        and (
            not filters.repository
            or repo.full_name.lower() == filters.repository.lower()
        )
        and (filters.min_stars is None or repo.stars >= filters.min_stars)
        and set(filters.required_labels).issubset(issue.labels)
        and not set(filters.excluded_labels).intersection(issue.labels)
    )


async def search_issues(
    request: SearchRequest,
    *,
    filters: RetrievalRequest | None = None,
) -> SearchResponse:
    query = discovery_query(request, filters) if filters else request.build_query()
    key_query = query
    if filters:
        key_query += repr(
            (
                filters.language,
                filters.min_stars,
                sorted(set(filters.required_labels)),
                sorted(set(filters.excluded_labels)),
            )
        )
    if isinstance(filters, ConstrainedRetrievalRequest):
        key_query += repr(
            (
                filters.allowed_languages,
                filters.allowed_repositories,
                filters.excluded_languages,
                filters.excluded_repositories,
            )
        )
    cache_key = generate_cache_key(key_query, request.limit)

    async with AsyncSessionLocal.begin() as session:
        cached = await get_cached_search(session, cache_key)
        if cached is not None:
            if filters is None:
                issues = await get_issues_by_ids(session, cached.issue_ids)
                await mark_issues_accessed(session, [issue.id for issue in issues])
            else:
                rows = await fetch_candidates(session, filters, cached.issue_ids)
                issues = [rows[item][0] for item in cached.issue_ids if item in rows]
            return _search_response(query, "cache", issues)

    repositories = []
    normalized_by_position: dict[int, IssueData] = {}
    async with GitHubClient() as github:
        results = await github.search_issues(query, limit=request.limit)
        issues_by_repo = defaultdict(list)
        for position, raw in enumerate(results):
            if "pull_request" in raw:
                continue

            repository_name = extract_repository_name(raw["repository_url"])
            issues_by_repo[repository_name].append((position, raw))

        for repository_name, matches in issues_by_repo.items():
            owner, repo = repository_name.split("/", 1)
            repository = await github.get_repository(owner, repo)
            accepted = []
            for position, raw in matches:
                issue = normalize_issue(raw, repository.id)
                if issue is not None and (
                    filters is None or _matches_discovery(issue, repository, filters)
                ):
                    accepted.append((position, issue))
            if accepted or filters is None:
                repositories.append(repository)
                normalized_by_position.update(accepted)

    normalized_issues = [
        normalized_by_position[position] for position in sorted(normalized_by_position)
    ]
    issue_ids = list(dict.fromkeys(issue.id for issue in normalized_issues))
    async with AsyncSessionLocal.begin() as session:
        for repository in sorted(repositories, key=lambda repository: repository.id):
            await upsert_repository(session, repository)
        await upsert_issues(
            session, sorted(normalized_issues, key=lambda issue: issue.id)
        )

        if filters is None:
            issues = await get_issues_by_ids(session, issue_ids)
            await mark_issues_accessed(session, [issue.id for issue in issues])
        else:
            rows = await fetch_candidates(session, filters, issue_ids)
            issues = [rows[item][0] for item in issue_ids if item in rows]
        eligible_ids = [issue.id for issue in issues]
        await save_cached_search(session, cache_key, query, eligible_ids)
        return _search_response(query, "github", issues)


def _search_response(
    query: str, source: str, issues: list[GitHubIssue]
) -> SearchResponse:
    return SearchResponse(
        query=query,
        source=source,
        count=len(issues),
        issues=[IssueResponse.model_validate(issue) for issue in issues],
    )
