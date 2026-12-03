from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import EMBEDDING_DIMENSION, settings
from app.database.connection import get_db
from app.database.embeddings import embedding_counts
from app.database.models import (
    GitHubIssue,
    Repository,
)
from app.schemas.issue import IssueResponse

router = APIRouter(
    prefix="/api/issues",
    tags=["GitHub Issues"],
)
database_dependency = Depends(get_db)


@router.get("", response_model=list[IssueResponse])
async def list_issues(
    language: str | None = None,
    unassigned: bool = False,
    label: str | None = None,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: AsyncSession = database_dependency,
):

    stmt = (
        select(GitHubIssue)
        .join(
            Repository,
            GitHubIssue.repository_id == Repository.id,
        )
        .where(GitHubIssue.state == "open")
    )

    if language:
        stmt = stmt.where(func.lower(Repository.language) == language.lower())

    if unassigned:
        stmt = stmt.where(GitHubIssue.assigned.is_(False))

    if label:
        stmt = stmt.where(GitHubIssue.labels.contains([label]))

    stmt = (
        stmt.order_by(
            GitHubIssue.updated_at.desc(),
            GitHubIssue.id.desc(),
        )
        .offset(offset)
        .limit(limit)
    )

    result = await db.execute(stmt)

    return result.scalars().all()


@router.get("/stats")
async def issue_stats(
    db: AsyncSession = database_dependency,
):

    counts = await embedding_counts(db, settings.embedding_model_identity)
    repositories = await db.scalar(select(func.count()).select_from(Repository))
    return {
        "total_issues": counts.total,
        "total_repositories": repositories,
        "unassigned_open_issues": counts.eligible,
        "embeddings": {
            "valid": counts.valid,
            "missing": counts.missing,
            "stale": counts.stale,
            "coverage_percent": (
                round(100 * counts.valid / counts.eligible, 2)
                if counts.eligible
                else 0.0
            ),
            "model": settings.embedding_model_identity,
            "dimensions": EMBEDDING_DIMENSION,
        },
    }


@router.get(
    "/{issue_id}",
    response_model=IssueResponse,
)
async def get_issue(
    issue_id: int,
    db: AsyncSession = database_dependency,
):

    issue = await db.get(
        GitHubIssue,
        issue_id,
    )

    if issue is None:
        raise HTTPException(
            status_code=404,
            detail="Issue not found",
        )

    return issue
