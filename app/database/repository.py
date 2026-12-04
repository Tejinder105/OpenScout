from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    GitHubIssue,
    Repository,
)
from app.schemas.issue import (
    IssueData,
    RepositoryData,
)
from app.utils.hashing import generate_content_hash


def public_catalog_issue():
    private_repository = (
        select(Repository.id)
        .where(Repository.id == GitHubIssue.repository_id, Repository.private.is_(True))
        .correlate(GitHubIssue)
        .exists()
    )
    return ~private_repository


async def mark_repository_private(session: AsyncSession, repository_id: int) -> None:
    await session.execute(
        update(Repository)
        .where(Repository.id == repository_id, Repository.private.is_not(True))
        .values(private=True, synced_at=func.now())
    )


async def upsert_repository(
    session: AsyncSession,
    repository: RepositoryData,
) -> None:

    stmt = insert(Repository).values(**repository.model_dump())

    stmt = stmt.on_conflict_do_update(
        index_elements=[Repository.id],
        set_={
            "full_name": stmt.excluded.full_name,
            "description": stmt.excluded.description,
            "language": stmt.excluded.language,
            "stars": stmt.excluded.stars,
            "html_url": stmt.excluded.html_url,
            "archived": func.coalesce(stmt.excluded.archived, Repository.archived),
            "private": func.coalesce(stmt.excluded.private, Repository.private),
            "has_issues": func.coalesce(
                stmt.excluded.has_issues, Repository.has_issues
            ),
            "pushed_at": func.coalesce(stmt.excluded.pushed_at, Repository.pushed_at),
            "synced_at": func.now(),
        },
    )

    await session.execute(stmt)


async def upsert_issues(
    session: AsyncSession,
    issues: list[IssueData],
) -> int:

    if not issues:
        return 0

    unique_issues = {}

    for issue in issues:
        data = issue.model_dump()

        data["content_hash"] = generate_content_hash(
            issue.title,
            issue.body,
        )

        previous = unique_issues.get(issue.id)

        if previous is None or data["updated_at"] >= previous["updated_at"]:
            unique_issues[issue.id] = data

    stmt = insert(GitHubIssue).values(list(unique_issues.values()))

    stmt = stmt.on_conflict_do_update(
        index_elements=[GitHubIssue.id],
        set_={
            "title": stmt.excluded.title,
            "body": stmt.excluded.body,
            "state": stmt.excluded.state,
            "labels": stmt.excluded.labels,
            "assigned": stmt.excluded.assigned,
            "locked": stmt.excluded.locked,
            "verification": None,
            "comments": stmt.excluded.comments,
            "html_url": stmt.excluded.html_url,
            "updated_at": stmt.excluded.updated_at,
            "content_hash": stmt.excluded.content_hash,
            "synced_at": func.now(),
        },
        where=(stmt.excluded.updated_at >= GitHubIssue.updated_at),
    )

    result = await session.execute(stmt)

    return result.rowcount


async def get_issues_by_ids(
    session: AsyncSession,
    issue_ids: list[int],
) -> list[GitHubIssue]:

    if not issue_ids:
        return []

    stmt = select(GitHubIssue).where(
        public_catalog_issue(),
        GitHubIssue.id.in_(issue_ids),
        GitHubIssue.state == "open",
        GitHubIssue.assigned.is_(False),
    )

    result = await session.execute(stmt)

    issues = result.scalars().all()

    issue_map = {issue.id: issue for issue in issues}

    # Preserve original search ranking.
    return [issue_map[issue_id] for issue_id in issue_ids if issue_id in issue_map]


async def mark_issues_accessed(
    session: AsyncSession,
    issue_ids: list[int],
) -> None:

    if not issue_ids:
        return

    stmt = (
        update(GitHubIssue)
        .where(GitHubIssue.id.in_(issue_ids))
        .values(last_accessed_at=func.now())
    )

    await session.execute(stmt)
