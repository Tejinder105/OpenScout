from dataclasses import dataclass

from sqlalchemy import func, literal_column, select, text
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.embeddings import eligible_issue, valid_embedding
from app.database.feedback import feedback_for_issue
from app.database.models import GitHubIssue, Repository
from app.database.repository import public_catalog_issue
from app.schemas.retrieval import ConstrainedRetrievalRequest, RetrievalRequest


@dataclass(frozen=True)
class Candidate:
    issue_id: int
    score: float


def metadata_filters(request: RetrievalRequest):
    filters = [eligible_issue(), public_catalog_issue()]
    recommending = (
        isinstance(request, ConstrainedRetrievalRequest) and request.for_recommendations
    )
    if recommending:
        filters.extend(
            (
                GitHubIssue.locked.is_(False),
                Repository.archived.is_not(True),
                Repository.has_issues.is_not(False),
            )
        )
        if request.feedback_user_id is not None:
            filters.append(
                ~feedback_for_issue(
                    GitHubIssue.id,
                    feedback_type="not_interested",
                    user_id=request.feedback_user_id,
                )
            )
    if request.language:
        filters.append(func.lower(Repository.language) == request.language.lower())
    if request.repository:
        filters.append(func.lower(Repository.full_name) == request.repository.lower())
    if request.min_stars is not None:
        filters.append(Repository.stars >= request.min_stars)
    if recommending and (request.required_labels or request.excluded_labels):
        label = func.jsonb_array_elements_text(GitHubIssue.labels).column_valued(
            "label"
        )
        for value in request.required_labels:
            filters.append(
                select(1)
                .where(func.lower(label) == value.lower())
                .correlate(GitHubIssue)
                .exists()
            )
        if request.excluded_labels:
            filters.append(
                ~select(1)
                .where(
                    func.lower(label).in_(
                        [item.lower() for item in request.excluded_labels]
                    )
                )
                .correlate(GitHubIssue)
                .exists()
            )
    elif request.required_labels:
        filters.append(GitHubIssue.labels.contains(request.required_labels))
    if request.excluded_labels and not recommending:
        filters.append(~GitHubIssue.labels.has_any(array(request.excluded_labels)))
    if isinstance(request, ConstrainedRetrievalRequest):
        language = func.lower(func.nullif(Repository.language, ""))
        repository = func.lower(Repository.full_name)
        for column, allowed, excluded in (
            (language, request.allowed_languages, request.excluded_languages),
            (repository, request.allowed_repositories, request.excluded_repositories),
        ):
            if allowed:
                filters.append(column.in_([value.lower() for value in allowed]))
            if excluded:
                filters.append(column.not_in([value.lower() for value in excluded]))
    return filters


def vector_statement(
    request: RetrievalRequest, embedding: list[float], *, approximate: bool
):
    distance = GitHubIssue.embedding.cosine_distance(embedding)
    limit = settings.RETRIEVAL_VECTOR_CANDIDATES
    stmt = select(GitHubIssue.id, distance.label("distance")).where(
        *metadata_filters(request),
        valid_embedding(settings.embedding_model_identity),
    )
    if (
        request.language
        or request.repository
        or request.min_stars is not None
        or isinstance(request, ConstrainedRetrievalRequest)
    ):
        stmt = stmt.join(Repository, GitHubIssue.repository_id == Repository.id)
    max_distance = 1 - settings.RETRIEVAL_MIN_SIMILARITY
    if approximate:
        nearest = (
            stmt.order_by(distance)
            .limit(limit)
            .cte("nearest")
            .prefix_with("MATERIALIZED")
        )
        return (
            select(nearest.c.id, nearest.c.distance)
            .where(nearest.c.distance <= max_distance)
            .order_by(nearest.c.distance, nearest.c.id)
        )
    # An expression order prevents pgvector choosing an approximate index for the baseline.
    return (
        stmt.where(distance <= max_distance)
        .order_by(distance + 0, GitHubIssue.id)
        .limit(limit)
    )


async def configure_hnsw(session: AsyncSession) -> None:
    await session.execute(
        select(
            func.set_config(
                "hnsw.ef_search", str(settings.RETRIEVAL_HNSW_EF_SEARCH), True
            )
        )
    )
    if settings.RETRIEVAL_HNSW_ITERATIVE:
        version = await session.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )
        if version and tuple(map(int, version.split(".")[:2])) >= (0, 8):
            await session.execute(
                select(func.set_config("hnsw.iterative_scan", "strict_order", True))
            )
            await session.execute(
                select(
                    func.set_config(
                        "hnsw.max_scan_tuples",
                        str(settings.RETRIEVAL_HNSW_MAX_SCAN_TUPLES),
                        True,
                    )
                )
            )


async def semantic_candidates(
    session: AsyncSession, request: RetrievalRequest, embedding: list[float]
):
    if settings.RETRIEVAL_HNSW_ENABLED:
        await configure_hnsw(session)
        rows = (
            await session.execute(
                vector_statement(request, embedding, approximate=True)
            )
        ).all()
        # Restrictive filters and dead tuples can leave an approximate scan short.
        target = min(request.limit, settings.RETRIEVAL_VECTOR_CANDIDATES)
        if len(rows) >= target:
            return [
                Candidate(issue_id, 1 - distance) for issue_id, distance in rows
            ], "hnsw"
    rows = await session.execute(
        vector_statement(request, embedding, approximate=False)
    )
    strategy = "exact_fallback" if settings.RETRIEVAL_HNSW_ENABLED else "exact"
    return [Candidate(issue_id, 1 - distance) for issue_id, distance in rows], strategy


def keyword_statement(request: RetrievalRequest):
    terms = (
        request.keyword_query
        if isinstance(request, ConstrainedRetrievalRequest) and request.keyword_query
        else request.query
    )
    query = func.websearch_to_tsquery(
        literal_column("'pg_catalog.simple'::regconfig"), terms
    )
    rank = func.ts_rank_cd(GitHubIssue.search_vector, query)
    return (
        select(GitHubIssue.id, rank.label("rank"))
        .join(Repository, GitHubIssue.repository_id == Repository.id)
        .where(
            *metadata_filters(request), GitHubIssue.search_vector.bool_op("@@")(query)
        )
        .order_by(rank.desc(), GitHubIssue.id)
        .limit(settings.RETRIEVAL_KEYWORD_CANDIDATES)
    )


async def keyword_candidates(
    session: AsyncSession, request: RetrievalRequest
) -> list[Candidate]:
    return [
        Candidate(issue_id, rank)
        for issue_id, rank in await session.execute(keyword_statement(request))
    ]


async def fetch_candidates(
    session: AsyncSession, request: RetrievalRequest, ids: list[int]
):
    if not ids:
        return {}
    stmt = (
        select(GitHubIssue, Repository)
        .join(Repository, GitHubIssue.repository_id == Repository.id)
        .where(GitHubIssue.id.in_(ids), *metadata_filters(request))
    )
    return {issue.id: (issue, repo) for issue, repo in await session.execute(stmt)}
