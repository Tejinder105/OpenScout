import logging

from app.database.connection import AsyncSessionLocal
from app.database.repository import (
    upsert_issues,
    upsert_repository,
)
from app.services.github import GitHubClient

logger = logging.getLogger(__name__)


async def ingest_repository(
    github: GitHubClient,
    full_name: str,
    max_pages: int = 3,
) -> int:

    owner, repo = full_name.split("/", 1)

    repository = await github.get_repository(
        owner,
        repo,
    )

    total = 0

    async for issues in github.get_issue_pages(
        owner=owner,
        repo=repo,
        repository_id=repository.id,
        max_pages=max_pages,
    ):
        eligible_issues = [
            issue for issue in issues if issue.state == "open" and not issue.assigned
        ]
        async with AsyncSessionLocal.begin() as session:
            await upsert_repository(session, repository)
            count = await upsert_issues(
                session,
                eligible_issues,
            )

        total += count

        logger.info(
            "%s: processed %s issues",
            full_name,
            count,
        )

    return total
