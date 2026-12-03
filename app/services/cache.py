from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import SearchCache


async def get_cached_search(
    session: AsyncSession,
    cache_key: str,
) -> SearchCache | None:
    stmt = (
        select(SearchCache)
        .where(
            SearchCache.cache_key == cache_key,
            SearchCache.expires_at > func.now(),
        )
        .execution_options(populate_existing=True)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()


async def save_cached_search(
    session: AsyncSession,
    cache_key: str,
    query: str,
    issue_ids: list[int],
) -> None:
    expires_at = datetime.now(UTC) + timedelta(hours=settings.SEARCH_CACHE_TTL_HOURS)
    stmt = insert(SearchCache).values(
        cache_key=cache_key,
        query=query,
        issue_ids=list(dict.fromkeys(issue_ids)),
        expires_at=expires_at,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SearchCache.cache_key],
        set_={
            "query": stmt.excluded.query,
            "issue_ids": stmt.excluded.issue_ids,
            "expires_at": stmt.excluded.expires_at,
            "created_at": func.now(),
        },
    )
    await session.execute(stmt)
