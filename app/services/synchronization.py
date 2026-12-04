import logging
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from sqlalchemy import func, or_, select, update

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.models import GitHubIssue, Repository
from app.database.repository import (
    mark_repository_private,
    upsert_issues,
    upsert_repository,
)
from app.services.github import GitHubClient, GitHubPrivateRepositoryError

logger = logging.getLogger(__name__)


async def get_repositories_for_sync(limit: int | None = None) -> list[Repository]:
    cutoff = datetime.now(UTC) - timedelta(hours=settings.SYNC_INTERVAL_HOURS)
    stmt = (
        select(Repository)
        .where(
            or_(
                Repository.last_synced_at.is_(None),
                Repository.last_synced_at <= cutoff,
            )
        )
        .order_by(Repository.last_synced_at.nulls_first(), Repository.id)
    )
    if limit is not None:
        stmt = stmt.limit(limit)
    async with AsyncSessionLocal() as session:
        return list(await session.scalars(stmt))


async def sync_repository(github: GitHubClient, repository: Repository) -> int:
    started_at = datetime.now(UTC)
    repository_id = repository.id
    checkpoint = repository.last_synced_at
    since = checkpoint
    if since is None:
        # On the first run, cover changes since the oldest tracked issue was fetched.
        async with AsyncSessionLocal() as session:
            since = await session.scalar(
                select(func.min(GitHubIssue.synced_at)).where(
                    GitHubIssue.repository_id == repository_id
                )
            )
        if since is None:
            since = started_at
    since -= timedelta(minutes=settings.SYNC_OVERLAP_MINUTES)

    owner, repo = repository.full_name.split("/", 1)
    try:
        remote = await github.get_repository(owner, repo)
    except GitHubPrivateRepositoryError as exc:
        if exc.repository_id != repository_id:
            raise
        async with AsyncSessionLocal.begin() as session:
            await mark_repository_private(session, repository_id)
            await session.execute(
                update(Repository)
                .where(Repository.id == repository_id)
                .values(last_synced_at=started_at)
            )
        return 0
    if remote.id != repository_id:
        raise ValueError("GitHub repository ID does not match the stored repository")

    total = 0
    async for page in github.get_updated_issue_pages(
        owner=owner,
        repo=repo,
        repository_id=repository_id,
        since=since,
        max_pages=settings.SYNC_MAX_PAGES,
    ):
        if not page:
            continue

        async with AsyncSessionLocal.begin() as session:
            # Lock matches so a concurrent deletion cannot turn a refresh into an insert.
            existing_ids = set(
                await session.scalars(
                    select(GitHubIssue.id)
                    .where(
                        GitHubIssue.repository_id == repository_id,
                        GitHubIssue.id.in_([issue.id for issue in page]),
                    )
                    .order_by(GitHubIssue.id)
                    .with_for_update()
                )
            )
            total += await upsert_issues(
                session, [issue for issue in page if issue.id in existing_ids]
            )

    async with AsyncSessionLocal.begin() as session:
        await upsert_repository(session, remote)
        await session.execute(
            update(Repository)
            .where(
                Repository.id == repository_id,
                Repository.last_synced_at.is_not_distinct_from(checkpoint),
            )
            .values(last_synced_at=started_at)
        )
    logger.info("Synchronized %s: %s issues refreshed", repository.full_name, total)
    return total


async def verify_issue(issue_id: int) -> bool:
    return await issue_availability(issue_id) == "open_unassigned"


async def issue_availability(
    issue_id: int,
) -> Literal["open_unassigned", "unavailable", "unknown", "inaccessible"]:
    async with AsyncSessionLocal() as session:
        stmt = (
            select(GitHubIssue.number, Repository.id, Repository.full_name)
            .join(Repository, GitHubIssue.repository_id == Repository.id)
            .where(GitHubIssue.id == issue_id, Repository.private.is_not(True))
        )
        result = await session.execute(stmt)
        row = result.one_or_none()
        if row is None:
            return "unknown"

    number, repository_id, full_name = row
    owner, repo = full_name.split("/", 1)
    async with GitHubClient() as github:
        try:
            updated_issue = await github.get_issue(owner, repo, number, repository_id)
        except GitHubPrivateRepositoryError as exc:
            if exc.repository_id == repository_id:
                async with AsyncSessionLocal.begin() as session:
                    await mark_repository_private(session, repository_id)
            return "inaccessible"
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):
                return "unavailable"
            if exc.response.status_code in (401, 403):
                return "inaccessible"
            raise

    if (
        updated_issue is not None
        and updated_issue.id == issue_id
        and updated_issue.state == "open"
        and not updated_issue.assigned
        and not updated_issue.locked
    ):
        return "open_unassigned"
    return "unavailable"
