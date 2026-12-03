from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import (
    Repository,
    GitHubIssue,
)
from app.schemas.issue import (
    RepositoryData,
    IssueData,
)


async def upsert_repository(
    session: AsyncSession,
    repository: RepositoryData,
) -> None:

    stmt = insert(Repository).values(
        **repository.model_dump()
    )

    stmt = stmt.on_conflict_do_update(
        index_elements=[Repository.id],
        set_={
            "full_name": stmt.excluded.full_name,
            "description": stmt.excluded.description,
            "language": stmt.excluded.language,
            "stars": stmt.excluded.stars,
            "html_url": stmt.excluded.html_url,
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

    # Deduplicate IDs inside the current batch.
    unique_issues = {
        issue.id: issue.model_dump()
        for issue in issues
    }

    stmt = insert(GitHubIssue).values(
        list(unique_issues.values())
    )

    stmt = stmt.on_conflict_do_update(
        index_elements=[GitHubIssue.id],
        set_={
            "title": stmt.excluded.title,
            "body": stmt.excluded.body,
            "state": stmt.excluded.state,
            "labels": stmt.excluded.labels,
            "assigned": stmt.excluded.assigned,
            "comments": stmt.excluded.comments,
            "html_url": stmt.excluded.html_url,
            "updated_at": stmt.excluded.updated_at,
            "synced_at": func.now(),
        },
        where=(
            stmt.excluded.updated_at
            >= GitHubIssue.updated_at
        ),
    )

    result = await session.execute(stmt)

    return result.rowcount