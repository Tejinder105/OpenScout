import asyncio
from collections.abc import AsyncIterator

import httpx

from app.config import settings
from app.schemas.issue import (
    RepositoryData,
    IssueData,
)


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
        labels=[
            label["name"]
            for label in raw.get("labels", [])
        ],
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
            headers["Authorization"] = (
                f"Bearer {settings.GITHUB_TOKEN}"
            )

        self.client = httpx.AsyncClient(
            base_url=settings.GITHUB_API_URL,
            headers=headers,
            timeout=30.0,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(
        self, exc_type, exc_val, exc_tb
    ):
        await self.client.aclose()

    async def _get(
        self,
        url: str,
        params: dict | None = None,
    ) -> httpx.Response:

        for attempt in range(3):
            try:
                response = await self.client.get(
                    url,
                    params=params,
                )

            except httpx.TransportError:
                if attempt == 2:
                    raise

                await asyncio.sleep(2 ** attempt)
                continue

            # Handle rate limits without aggressive retries.
            if response.status_code in (403, 429):
                if (
                    response.status_code == 429
                    or response.headers.get(
                        "x-ratelimit-remaining"
                    ) == "0"
                    or "retry-after" in response.headers
                    or "rate limit" in response.text.lower()
                ):
                    raise RuntimeError(
                        "GitHub API rate limit reached. "
                        "Stop ingestion and retry later."
                    )

            if response.status_code in (500, 502, 503, 504):
                if attempt < 2:
                    await asyncio.sleep(2 ** attempt)
                    continue

            response.raise_for_status()
            return response

        raise RuntimeError("GitHub API request failed")

    async def get_repository(
        self,
        owner: str,
        repo: str,
    ) -> RepositoryData:

        response = await self._get(
            f"/repos/{owner}/{repo}"
        )

        data = response.json()

        return RepositoryData(
            id=data["id"],
            full_name=data["full_name"],
            description=data.get("description"),
            language=data.get("language"),
            stars=data.get("stargazers_count", 0),
            html_url=data["html_url"],
        )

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

            next_url = response.links.get(
                "next", {}
            ).get("url")

            if not next_url:
                break

            # Only follow trusted GitHub pagination URLs.
            if httpx.URL(next_url).host != "api.github.com":
                raise RuntimeError(
                    "Unexpected pagination host"
                )

            url = next_url
            params = None