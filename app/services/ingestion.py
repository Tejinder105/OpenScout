import logging

from app.database.connection import AsyncSessionLocal
from app.database.repository import (
    upsert_repository,
    upsert_issues,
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

    async with AsyncSessionLocal.begin() as session:
        await upsert_repository(
            session,
            repository,
        )

    total = 0

    async for issues in github.get_issue_pages(
        owner=owner,
        repo=repo,
        repository_id=repository.id,
        max_pages=max_pages,
    ):

        async with AsyncSessionLocal.begin() as session:
            count = await upsert_issues(
                session,
                issues,
            )

        total += count

        logger.info(
            "%s: processed %s issues",
            full_name,
            count,
        )

    return total