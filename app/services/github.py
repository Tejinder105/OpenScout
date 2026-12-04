import asyncio
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from random import uniform

import httpx

from app.config import settings
from app.schemas.issue import (
    IssueData,
    RepositoryData,
)
from app.telemetry import increment


@dataclass
class GitHubRequestBudget:
    remaining: int
    attempted: int = 0

    def consume(self) -> None:
        if self.remaining <= 0:
            raise GitHubBudgetExceeded("GitHub request budget exhausted")
        self.remaining -= 1
        self.attempted += 1


github_request_budget: ContextVar[GitHubRequestBudget | None] = ContextVar(
    "github_request_budget", default=None
)


class GitHubBudgetExceeded(RuntimeError):
    pass


class GitHubPrivateRepositoryError(ValueError):
    def __init__(self, repository_id: int):
        super().__init__("GitHub repository is private")
        self.repository_id = repository_id


def normalize_issue(
    raw: dict,
    repository_id: int,
) -> IssueData | None:

    # GitHub also returns pull requests as issues.
    if "pull_request" in raw:
        return None

    return IssueData(
        id=raw["id"],
        repository_id=repository_id,
        number=raw["number"],
        title=raw["title"],
        body=raw.get("body") or "",
        state=raw["state"],
        labels=[label["name"] for label in raw.get("labels", [])],
        assigned=bool(raw.get("assignees") or raw.get("assignee")),
        comments=raw.get("comments", 0),
        html_url=raw["html_url"],
        created_at=raw["created_at"],
        updated_at=raw["updated_at"],
        locked=raw.get("locked", False),
    )


@dataclass
class IssueSnapshot:
    issue: IssueData | None
    etag: str | None
    not_modified: bool = False
    repository: dict | None = None


github_http_client: ContextVar[httpx.AsyncClient | None] = ContextVar(
    "github_http_client", default=None
)


def make_http_client() -> httpx.AsyncClient:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "OpenSourceMatch-AI",
    }
    if settings.GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"
    return httpx.AsyncClient(
        base_url=settings.GITHUB_API_URL,
        headers=headers,
        timeout=httpx.Timeout(10, connect=4),
        limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
    )


def retry_after(value: str | None) -> int | None:
    if not value:
        return None
    try:
        seconds = int(value)
    except ValueError:
        try:
            seconds = int(
                (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (TypeError, ValueError, OverflowError):
            return None
    return max(0, seconds)


class GitHubClient:
    def __init__(self):
        shared = github_http_client.get()
        self.client = shared if shared is not None else make_http_client()
        self.owns_client = shared is None
        self._issue_repositories: dict[tuple[str, str], RepositoryData] = {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        if self.owns_client:
            await self.client.aclose()

    async def _get(
        self,
        url: str,
        params: dict | None = None,
        *,
        etag: str | None = None,
    ) -> httpx.Response:
        target = httpx.URL(url)
        configured = httpx.URL(settings.GITHUB_API_URL)
        if target.is_absolute_url and (
            target.scheme != configured.scheme
            or target.host != configured.host
            or target.port != configured.port
        ):
            raise ValueError("Unexpected GitHub API origin")
        for attempt in range(3):
            budget = github_request_budget.get()
            if budget is not None:
                budget.consume()
            try:
                increment("github_requests")
                response = await self.client.get(
                    url,
                    params=params,
                    **({"headers": {"If-None-Match": etag}} if etag else {}),
                )

            except httpx.TransportError:
                if attempt == 2:
                    raise

                await asyncio.sleep(uniform(0.15, 0.3) * 2**attempt)
                continue

            # Handle rate limits without aggressive retries.
            if response.status_code in (403, 429) and (
                response.status_code == 429
                or response.headers.get("x-ratelimit-remaining") == "0"
                or "retry-after" in response.headers
                or "rate limit" in response.text.lower()
            ):
                increment("github_rate_limits")
                raise GitHubRateLimitError(
                    "GitHub API rate limit reached.",
                    retry_after(response.headers.get("retry-after")),
                )

            if response.status_code == 304 and etag:
                return response
            if response.status_code in (500, 502, 503, 504) and attempt < 2:
                requested = retry_after(response.headers.get("retry-after"))
                if requested is None and "retry-after" not in response.headers:
                    await asyncio.sleep(uniform(0.15, 0.3) * 2**attempt)
                    continue
                if requested is not None and requested <= 2:
                    await asyncio.sleep(requested)
                    continue

            response.raise_for_status()
            return response

        raise RuntimeError("GitHub API request failed")

    async def get_repository(
        self,
        owner: str,
        repo: str,
    ) -> RepositoryData:

        repository = await self._get_repository(f"/repos/{owner}/{repo}")
        self._issue_repositories[(owner.casefold(), repo.casefold())] = repository
        return repository

    async def get_repository_by_id(self, repository_id: int) -> RepositoryData:
        return await self._get_repository(f"/repositories/{repository_id}")

    async def _get_repository(self, path: str) -> RepositoryData:
        response = await self._get(path)

        data = response.json()
        if data.get("private") is True:
            raise GitHubPrivateRepositoryError(data["id"])
        if data.get("private") is not False:
            raise ValueError("GitHub repository visibility is unknown")

        return RepositoryData(
            id=data["id"],
            full_name=data["full_name"],
            description=data.get("description"),
            language=data.get("language"),
            stars=data.get("stargazers_count", 0),
            html_url=data["html_url"],
            archived=data.get("archived"),
            private=data.get("private"),
            has_issues=data.get("has_issues"),
            pushed_at=data.get("pushed_at"),
        )

    async def get_public_profile(self, username: str) -> dict:
        return (await self._get(f"/users/{username}")).json()

    async def get_public_repositories(self, username: str, limit: int) -> list[dict]:
        response = await self._get(
            f"/users/{username}/repos",
            params={"type": "owner", "sort": "updated", "per_page": limit},
        )
        return [row for row in response.json()[:limit] if row.get("private") is False]

    async def get_issue_pages(
        self,
        owner: str,
        repo: str,
        repository_id: int,
        max_pages: int = 3,
    ) -> AsyncIterator[list[IssueData]]:

        url = f"/repos/{owner}/{repo}/issues"

        params = {
            "state": "open",
            "per_page": 100,
            "sort": "updated",
            "direction": "desc",
        }

        for _ in range(max_pages):
            response = await self._get(
                url,
                params=params,
            )

            issues = []

            for raw in response.json():
                issue = normalize_issue(
                    raw,
                    repository_id,
                )

                if issue is not None:
                    issues.append(issue)

            yield issues

            next_url = response.links.get("next", {}).get("url")

            if not next_url:
                break

            # Only follow trusted GitHub pagination URLs.
            if httpx.URL(next_url).host != "api.github.com":
                raise RuntimeError("Unexpected pagination host")

            url = next_url
            params = None

    async def search_issues(
        self,
        query: str,
        limit: int = 100,
    ) -> list[dict]:
        if not 1 <= limit <= 200:
            raise ValueError("Search limit must be between 1 and 200")

        items = []
        per_page = min(limit, 100)
        page = 1
        while len(items) < limit:
            response = await self._get(
                "/search/issues",
                params={
                    "q": query,
                    "per_page": per_page,
                    "page": page,
                },
            )
            data = response.json()
            if data.get("incomplete_results"):
                raise GitHubIncompleteSearchError(
                    "GitHub returned an incomplete search"
                )

            batch = data.get("items", [])
            if not batch:
                break

            items.extend(batch)
            if "next" not in response.links:
                break

            page += 1

        return items[:limit]

    async def get_updated_issue_pages(
        self,
        owner: str,
        repo: str,
        repository_id: int,
        since: datetime,
        max_pages: int = 50,
    ) -> AsyncIterator[list[IssueData]]:
        url = f"/repos/{owner}/{repo}/issues"
        params = {
            "state": "all",
            "since": since.isoformat(),
            "sort": "updated",
            "direction": "asc",
            "per_page": 100,
        }
        for page in range(1, max_pages + 1):
            response = await self._get(url, params=params)
            issues = []
            for raw in response.json():
                issue = normalize_issue(raw, repository_id)
                if issue is not None:
                    issues.append(issue)

            yield issues

            next_url = response.links.get("next", {}).get("url")
            if not next_url:
                break

            next_page = httpx.URL(next_url)
            if next_page.scheme != "https" or next_page.host != "api.github.com":
                raise RuntimeError("Unexpected pagination host")

            if page == max_pages:
                raise GitHubIssuePageLimitError(
                    f"More updates are available for {owner}/{repo} after {max_pages} pages"
                )

            url = next_url
            params = None

    async def get_issue(
        self,
        owner: str,
        repo: str,
        number: int,
        repository_id: int,
    ) -> IssueData | None:
        snapshot = await self.get_issue_snapshot(owner, repo, number, repository_id)
        if snapshot.repository and (
            snapshot.repository.get("archived") is True
            or snapshot.repository.get("has_issues") is False
        ):
            return None
        return snapshot.issue

    async def get_issue_snapshot(
        self,
        owner: str,
        repo: str,
        number: int,
        repository_id: int,
        *,
        etag: str | None = None,
    ) -> IssueSnapshot:
        path = f"/repos/{owner}/{repo}/issues/{number}"
        response = await self._get(path, **({"etag": etag} if etag else {}))
        unchanged = response.status_code == 304
        raw = {} if unchanged else response.json()
        if "pull_request" in raw:
            return IssueSnapshot(None, response.headers.get("etag"))
        if not unchanged and (
            not isinstance(raw.get("locked"), bool)
            or not isinstance(raw.get("assignees"), list)
        ):
            raise ValueError("GitHub issue availability fields are missing or invalid")

        # Issue responses may omit repository metadata, including on HTTP 304.
        # Do not accept content readable only through a token with private access.
        repository_data = raw.get("repository")
        if isinstance(repository_data, dict) and repository_data.get("private") is True:
            raise GitHubPrivateRepositoryError(repository_data.get("id", repository_id))
        if not (
            isinstance(repository_data, dict)
            and repository_data.get("id") == repository_id
            and repository_data.get("private") is False
            and isinstance(repository_data.get("archived"), bool)
        ):
            key = (owner.casefold(), repo.casefold())
            repository = self._issue_repositories.get(key)
            if repository is None:
                repository = await self.get_repository(owner, repo)
            if repository.id != repository_id or repository.archived is None:
                raise ValueError(
                    "GitHub repository identity or archive status could not be verified"
                )
            repository_data = repository.model_dump(exclude_none=True)
        return IssueSnapshot(
            None if unchanged else normalize_issue(raw, repository_id),
            etag if unchanged else response.headers.get("etag"),
            not_modified=unchanged,
            repository=repository_data,
        )


class GitHubRateLimitError(RuntimeError):
    def __init__(
        self,
        message: str = "GitHub API rate limit reached.",
        retry_seconds: int | None = None,
    ):
        super().__init__(message)
        self.retry_seconds = retry_seconds


class GitHubIncompleteSearchError(RuntimeError):
    pass


class GitHubIssuePageLimitError(RuntimeError):
    pass
