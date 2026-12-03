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
from app.schemas.issue import IssueData, IssueResponse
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


async def search_issues(request: SearchRequest) -> SearchResponse:
    query = request.build_query()
    cache_key = generate_cache_key(query, request.limit)

    async with AsyncSessionLocal.begin() as session:
        cached = await get_cached_search(session, cache_key)
        if cached is not None:
            issues = await get_issues_by_ids(session, cached.issue_ids)
            await mark_issues_accessed(session, [issue.id for issue in issues])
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
            repositories.append(repository)
            for position, raw in matches:
                issue = normalize_issue(raw, repository.id)
                if issue is not None:
                    normalized_by_position[position] = issue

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

        issues = await get_issues_by_ids(session, issue_ids)
        eligible_ids = [issue.id for issue in issues]
        await save_cached_search(session, cache_key, query, eligible_ids)
        await mark_issues_accessed(session, eligible_ids)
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
