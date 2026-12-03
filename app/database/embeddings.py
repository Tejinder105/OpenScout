from dataclasses import dataclass

from sqlalchemy import and_, func, not_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import GitHubIssue
from app.utils.hashing import generate_content_hash


@dataclass(frozen=True)
class IssueForEmbedding:
    id: int
    title: str
    body: str
    content_hash: str | None


def eligible_issue():
    return and_(GitHubIssue.state == "open", GitHubIssue.assigned.is_(False))


def valid_content_hash():
    return and_(
        GitHubIssue.content_hash.is_not(None),
        GitHubIssue.content_hash.regexp_match("^[0-9a-f]{64}$"),
    )


def valid_embedding(model_identity: str):
    return and_(
        GitHubIssue.embedding.is_not(None),
        valid_content_hash(),
        GitHubIssue.embedding_model.is_not_distinct_from(model_identity),
        GitHubIssue.embedding_content_hash.is_not_distinct_from(
            GitHubIssue.content_hash
        ),
    )


async def embedding_counts(
    session: AsyncSession,
    model_identity: str,
    *,
    issue_ids: list[int] | None = None,
):
    eligible = eligible_issue()
    valid = valid_embedding(model_identity)
    stmt = select(
        func.count().label("total"),
        func.count().filter(eligible).label("eligible"),
        func.count().filter(eligible, valid).label("valid"),
        func.count().filter(eligible, GitHubIssue.embedding.is_(None)).label("missing"),
        func.count()
        .filter(eligible, GitHubIssue.embedding.is_not(None), not_(valid))
        .label("stale"),
    ).select_from(GitHubIssue)
    if issue_ids is not None:
        stmt = stmt.where(GitHubIssue.id.in_(issue_ids))
    return (await session.execute(stmt)).one()


async def select_embedding_batch(
    session: AsyncSession,
    model_identity: str,
    limit: int,
    after_id: int | None,
    *,
    issue_ids: list[int] | None = None,
) -> list[IssueForEmbedding]:
    stmt = (
        select(
            GitHubIssue.id,
            GitHubIssue.title,
            GitHubIssue.body,
            GitHubIssue.content_hash,
        )
        .where(eligible_issue(), not_(valid_embedding(model_identity)))
        .order_by(GitHubIssue.id)
        .limit(limit)
    )
    if after_id is not None:
        stmt = stmt.where(GitHubIssue.id > after_id)
    if issue_ids is not None:
        stmt = stmt.where(GitHubIssue.id.in_(issue_ids))
    return [IssueForEmbedding(*row) for row in await session.execute(stmt)]


async def ensure_issue_hash(
    session: AsyncSession, issue: IssueForEmbedding
) -> str | None:
    content_hash = generate_content_hash(issue.title, issue.body)
    if issue.content_hash == content_hash:
        return content_hash
    # Repair legacy rows without overwriting a concurrent ingestion update.
    stmt = (
        update(GitHubIssue)
        .where(
            GitHubIssue.id == issue.id,
            eligible_issue(),
            GitHubIssue.title == issue.title,
            GitHubIssue.body == issue.body,
            GitHubIssue.content_hash.is_not_distinct_from(issue.content_hash),
        )
        .values(content_hash=content_hash)
        .returning(GitHubIssue.content_hash)
    )
    return await session.scalar(stmt)


async def store_issue_embedding(
    session: AsyncSession,
    issue: IssueForEmbedding,
    content_hash: str,
    model_identity: str,
    vector: list[float],
) -> bool:
    stmt = (
        update(GitHubIssue)
        .where(
            GitHubIssue.id == issue.id,
            eligible_issue(),
            GitHubIssue.content_hash == content_hash,
            GitHubIssue.title == issue.title,
            GitHubIssue.body == issue.body,
            or_(
                GitHubIssue.embedding.is_(None),
                GitHubIssue.embedding_model.is_distinct_from(model_identity),
                GitHubIssue.embedding_content_hash.is_distinct_from(content_hash),
            ),
        )
        .values(
            embedding=vector,
            embedding_model=model_identity,
            embedding_content_hash=content_hash,
            embedded_at=func.now(),
        )
        .returning(GitHubIssue.id)
    )
    return (await session.scalar(stmt)) is not None
