import argparse
import asyncio
from datetime import UTC, datetime, timedelta
from itertools import batched

from sqlalchemy import and_, delete, func, or_, select

from app.config import settings
from app.database.connection import AsyncSessionLocal, engine
from app.database.feedback import feedback_for_issue
from app.database.feedback_models import (
    RecommendationFeedback,
    RecommendationItem,
    RecommendationRun,
)
from app.database.models import GitHubIssue, Repository, SearchCache


async def run(apply_changes: bool = False) -> None:
    now = datetime.now(UTC)
    unused_cutoff = now - timedelta(days=settings.UNUSED_ISSUE_RETENTION_DAYS)
    closed_cutoff = now - timedelta(days=settings.CLOSED_ISSUE_RETENTION_DAYS)
    expired_cache = SearchCache.expires_at <= now
    eligible_issue = and_(
        ~feedback_for_issue(GitHubIssue.id, feedback_type="bookmarked"),
        or_(
            and_(
                GitHubIssue.state == "open",
                GitHubIssue.last_accessed_at <= unused_cutoff,
            ),
            and_(
                GitHubIssue.state == "closed", GitHubIssue.updated_at <= closed_cutoff
            ),
        ),
    )
    exposure_cutoff = now - timedelta(days=settings.FEEDBACK_RETENTION_DAYS)
    protected_runs = (
        select(1)
        .select_from(RecommendationItem)
        .join(
            RecommendationFeedback,
            RecommendationFeedback.recommendation_item_id == RecommendationItem.id,
        )
        .where(
            RecommendationItem.run_id == RecommendationRun.id,
            or_(
                RecommendationFeedback.feedback_type == "bookmarked",
                RecommendationFeedback.updated_at > exposure_cutoff,
            ),
        )
        .exists()
    )
    expired_runs = and_(
        RecommendationRun.created_at <= exposure_cutoff, ~protected_runs
    )
    repository_issues = select(GitHubIssue.id).where(
        GitHubIssue.repository_id == Repository.id
    )

    try:
        async with AsyncSessionLocal.begin() as session:
            if apply_changes:
                exposure_count = (
                    await session.execute(delete(RecommendationRun).where(expired_runs))
                ).rowcount
                expired = await session.execute(
                    delete(SearchCache).where(expired_cache)
                )
                deleted = await session.execute(
                    delete(GitHubIssue).where(eligible_issue)
                )
                expired_count = expired.rowcount
                issue_count = deleted.rowcount

                orphaned = ~repository_issues.exists()
                # Lock parents, then recheck in a separate statement so the FK
                # cascade cannot delete an issue inserted concurrently.
                repository_ids = list(
                    await session.scalars(
                        select(Repository.id)
                        .where(orphaned)
                        .order_by(Repository.id)
                        .with_for_update(skip_locked=True)
                    )
                )
                repository_count = 0
                for ids in batched(repository_ids, 1000):
                    result = await session.execute(
                        delete(Repository).where(Repository.id.in_(ids), orphaned)
                    )
                    repository_count += result.rowcount
            else:
                exposure_count = await session.scalar(
                    select(func.count())
                    .select_from(RecommendationRun)
                    .where(expired_runs)
                )
                expired_count = await session.scalar(
                    select(func.count()).select_from(SearchCache).where(expired_cache)
                )
                issue_count = await session.scalar(
                    select(func.count()).select_from(GitHubIssue).where(eligible_issue)
                )
                repository_count = await session.scalar(
                    select(func.count())
                    .select_from(Repository)
                    .where(~repository_issues.where(~eligible_issue).exists())
                )
    finally:
        await engine.dispose()

    if apply_changes:
        print(f"Expired recommendation runs deleted: {exposure_count}")
        print(f"Expired search cache entries deleted: {expired_count}")
        print(f"Issues deleted: {issue_count}")
        print(f"Repositories deleted: {repository_count}")
    else:
        print(f"Recommendation runs eligible for expiration: {exposure_count}")
        print(f"Expired search cache entries: {expired_count}")
        print(f"Issues eligible for deletion: {issue_count}")
        print(f"Repositories eligible for deletion after cleanup: {repository_count}")
        print("Dry run only. Use --apply to delete records.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Remove expired search cache and old issues.",
        allow_abbrev=False,
    )
    parser.add_argument("--apply", action="store_true", help="Delete eligible records.")
    args = parser.parse_args()
    asyncio.run(run(apply_changes=args.apply))
