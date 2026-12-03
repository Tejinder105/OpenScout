import asyncio
from collections.abc import AsyncIterator
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

import httpx

from app.config import settings
from app.schemas.issue import (
    IssueData,
    RepositoryData,
)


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
        assigned=bool(raw.get("assignees")),
        comments=raw.get("comments", 0),
        html_url=raw["html_url"],
        created_at=raw["created_at"],
        updated_at=raw["updated_at"],
    )


class GitHubClient:
    def __init__(self):
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "OpenSourceMatch-AI",
        }

        if settings.GITHUB_TOKEN:
            headers["Authorization"] = f"Bearer {settings.GITHUB_TOKEN}"

        self.client = httpx.AsyncClient(
            base_url=settings.GITHUB_API_URL,
            headers=headers,
            timeout=30.0,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.client.aclose()

    async def _get(
        self,
        url: str,
        params: dict | None = None,
    ) -> httpx.Response:

        for attempt in range(3):
            budget = github_request_budget.get()
            if budget is not None:
                budget.consume()
            try:
                response = await self.client.get(
                    url,
                    params=params,
                )

            except httpx.TransportError:
                if attempt == 2:
                    raise

                await asyncio.sleep(2**attempt)
                continue

            # Handle rate limits without aggressive retries.
            if response.status_code in (403, 429) and (
                response.status_code == 429
                or response.headers.get("x-ratelimit-remaining") == "0"
                or "retry-after" in response.headers
                or "rate limit" in response.text.lower()
            ):
                raise GitHubRateLimitError("GitHub API rate limit reached.")

            if response.status_code in (500, 502, 503, 504) and attempt < 2:
                await asyncio.sleep(2**attempt)
                continue

            response.raise_for_status()
            return response

        raise RuntimeError("GitHub API request failed")

    async def get_repository(
        self,
        owner: str,
        repo: str,
    ) -> RepositoryData:

        return await self._get_repository(f"/repos/{owner}/{repo}")

    async def get_repository_by_id(self, repository_id: int) -> RepositoryData:
        return await self._get_repository(f"/repositories/{repository_id}")

    async def _get_repository(self, path: str) -> RepositoryData:
        response = await self._get(path)

        data = response.json()
        if data.get("private"):
            raise ValueError("Private repositories are not supported")

        return RepositoryData(
            id=data["id"],
            full_name=data["full_name"],
            description=data.get("description"),
            language=data.get("language"),
            stars=data.get("stargazers_count", 0),
            html_url=data["html_url"],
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
        response = await self._get(f"/repos/{owner}/{repo}/issues/{number}")
        return normalize_issue(response.json(), repository_id)


class GitHubRateLimitError(RuntimeError):
    pass


class GitHubIncompleteSearchError(RuntimeError):
    pass


class GitHubIssuePageLimitError(RuntimeError):
    pass
