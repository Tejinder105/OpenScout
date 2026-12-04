import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import httpx

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.repository import mark_issues_accessed
from app.database.retrieval import (
    Candidate,
    fetch_candidates,
    keyword_candidates,
    semantic_candidates,
)
from app.schemas.issue import IssueResponse
from app.schemas.retrieval import (
    ConstrainedRetrievalRequest,
    RetrievalDiagnostics,
    RetrievalRepository,
    RetrievalRequest,
    RetrievalResponse,
    RetrievedIssue,
)
from app.schemas.search import SearchRequest
from app.services.embedding_pipeline import process_embeddings
from app.services.embeddings import EmbeddingError, embed_query
from app.services.github import (
    GitHubBudgetExceeded,
    GitHubIncompleteSearchError,
    GitHubRateLimitError,
    github_request_budget,
)
from app.services.search import search_issues

logger = logging.getLogger(__name__)


@dataclass
class RankedCandidate:
    issue_id: int
    semantic_similarity: float | None = None
    keyword_rank: float | None = None
    combined_score: float = 0


def reciprocal_rank_fusion(
    semantic: list[Candidate],
    keyword: list[Candidate],
    k: int,
) -> list[RankedCandidate]:
    candidates: dict[int, RankedCandidate] = {}
    for ranking, score_field in (
        (semantic, "semantic_similarity"),
        (keyword, "keyword_rank"),
    ):
        for rank, candidate in enumerate(ranking, 1):
            result = candidates.setdefault(
                candidate.issue_id, RankedCandidate(candidate.issue_id)
            )
            if getattr(result, score_field) is None:
                setattr(result, score_field, candidate.score)
                result.combined_score += 1 / (k + rank)
    return sorted(
        candidates.values(), key=lambda item: (-item.combined_score, item.issue_id)
    )


@dataclass
class LocalResults:
    results: list[RetrievedIssue]
    diagnostics: RetrievalDiagnostics


async def local_retrieval(
    request: RetrievalRequest,
    embedding: list[float] | None,
) -> LocalResults:
    async with AsyncSessionLocal() as session:
        await session.connection(
            execution_options={"isolation_level": "REPEATABLE READ"}
        )
        keywords = (
            await keyword_candidates(session, request)
            if request.mode != "semantic"
            else []
        )
        semantic, strategy = (
            await semantic_candidates(session, request, embedding)
            if embedding is not None
            else ([], "none")
        )
        if request.mode == "hybrid":
            ranked = reciprocal_rank_fusion(
                semantic, keywords, settings.RETRIEVAL_RRF_K
            )
        elif request.mode == "semantic":
            ranked = [
                RankedCandidate(row.issue_id, semantic_similarity=row.score)
                for row in semantic
            ]
        else:
            ranked = [
                RankedCandidate(row.issue_id, keyword_rank=row.score)
                for row in keywords
            ]
        rows = await fetch_candidates(
            session, request, [candidate.issue_id for candidate in ranked]
        )
        results = []
        for candidate in ranked:
            if candidate.issue_id not in rows:
                continue
            issue, repo = rows[candidate.issue_id]
            results.append(
                RetrievedIssue(
                    issue=IssueResponse.model_validate(issue),
                    repository=RetrievalRepository.model_validate(
                        repo, from_attributes=True
                    ),
                    synced_at=issue.synced_at,
                    semantic_similarity=candidate.semantic_similarity,
                    keyword_rank=candidate.keyword_rank,
                    combined_score=candidate.combined_score
                    if request.mode == "hybrid"
                    else None,
                )
            )

    sufficient, fresh_count = local_coverage(
        request,
        [
            (result.synced_at, result.semantic_similarity)
            for result in results[: request.limit]
        ],
    )
    return LocalResults(
        results,
        RetrievalDiagnostics(
            local_sufficient=sufficient,
            semantic_candidates=len(semantic),
            keyword_candidates=len(keywords),
            fresh_candidates=fresh_count,
            vector_strategy=strategy,
        ),
    )


def local_coverage(
    request: RetrievalRequest, signals: list[tuple[datetime, float | None]]
) -> tuple[bool, int]:
    target = min(request.limit, settings.RETRIEVAL_MIN_LOCAL_CANDIDATES)
    fresh_cutoff = datetime.now(UTC) - timedelta(hours=settings.RETRIEVAL_FRESH_HOURS)
    fresh = [score for synced_at, score in signals if synced_at >= fresh_cutoff]
    strong = sum(
        score is not None and score >= settings.RETRIEVAL_COVERAGE_SIMILARITY
        for score in fresh
    )
    sufficient = len(fresh) >= target and (
        request.mode == "keyword"
        or strong >= target * settings.RETRIEVAL_MIN_VECTOR_FRACTION
    )
    return sufficient, len(fresh)


_COMMON_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "at",
    "be",
    "by",
    "can",
    "for",
    "from",
    "help",
    "i",
    "in",
    "is",
    "it",
    "me",
    "of",
    "on",
    "or",
    "the",
    "to",
    "with",
    "want",
    "work",
    "like",
    "find",
    "looking",
    "issue",
    "issues",
    "contribution",
    "contributions",
}


def discovery_request(request: RetrievalRequest) -> SearchRequest | None:
    words = (
        request.discovery_keywords
        or list(
            dict.fromkeys(
                word
                for word in re.findall(
                    r"[a-zA-Z0-9][a-zA-Z0-9_+.#-]{0,39}", request.query.lower()
                )
                if len(word) > 1 and word not in _COMMON_WORDS
            )
        )[:5]
    )
    if not words and not request.repository and not request.language:
        return None
    keywords = " ".join(words)
    if len(keywords) > 200:
        keywords = " ".join(words[:-1])
    limit = min(settings.SEARCH_MAX_LIMIT, settings.RETRIEVAL_DISCOVERY_LIMIT)
    budget = github_request_budget.get()
    if budget is not None:
        # In the worst case each result needs one separate repository lookup.
        limit = min(limit, request.limit, max(1, budget.remaining - 1))
    return SearchRequest(keywords=keywords, limit=limit)


async def retrieve_issues(request: RetrievalRequest) -> RetrievalResponse:
    clock = asyncio.get_running_loop().time
    started = clock()
    deadline = started + settings.RETRIEVAL_TIMEOUT_SECONDS
    work_deadline = deadline - min(0.2, settings.RETRIEVAL_TIMEOUT_SECONDS / 10)
    snapshot = None
    triggered = False
    reason = None
    initial_ids: set[int] = set()
    discovered_ids: list[int] = []
    embedding = None
    try:
        async with asyncio.timeout_at(work_deadline):
            if request.mode == "keyword" or (
                request.mode == "hybrid" and not settings.RETRIEVAL_EMBED_FIRST
            ):
                snapshot = await local_retrieval(request, None)
            if request.mode != "keyword":
                try:
                    reserve = min(1.0, settings.RETRIEVAL_TIMEOUT_SECONDS / 4)
                    embedding_deadline = (
                        work_deadline - reserve
                        if request.mode == "hybrid" and snapshot is None
                        else work_deadline
                    )
                    async with asyncio.timeout_at(embedding_deadline):
                        embedding = await embed_query(request.query)
                except EmbeddingError:
                    if request.mode == "semantic":
                        raise
                    logger.warning("Hybrid search query embedding unavailable")
                    reason = "embedding_unavailable"
                except TimeoutError:
                    if request.mode == "semantic":
                        raise
                    reason = "embedding_timeout"
                if embedding is not None or snapshot is None:
                    snapshot = await local_retrieval(request, embedding)

            initial_ids = {result.issue.id for result in snapshot.results}
            if (
                not snapshot.diagnostics.local_sufficient
                and request.allow_github_discovery
                and settings.RETRIEVAL_GITHUB_ENABLED
                and settings.RETRIEVAL_DISCOVERY_ATTEMPTS
            ):
                discovery = discovery_request(request)
                if discovery:
                    triggered = True
                    try:
                        # Keep GitHub discovery cache entries shared and independent of feedback.
                        discovery_filters = (
                            request.model_copy(update={"feedback_user_id": None})
                            if isinstance(request, ConstrainedRetrievalRequest)
                            else request
                        )
                        found = await search_issues(
                            discovery, filters=discovery_filters
                        )
                    except GitHubRateLimitError:
                        reason = "github_rate_limited"
                    except GitHubBudgetExceeded:
                        reason = "github_budget_exhausted"
                    except (
                        GitHubIncompleteSearchError,
                        httpx.HTTPError,
                        ValueError,
                        KeyError,
                        RuntimeError,
                    ):
                        logger.warning("GitHub discovery unavailable")
                        reason = "github_unavailable"
                    else:
                        reason = found.partial_reason or reason
                        discovered_ids = list(
                            dict.fromkeys(item.id for item in found.issues)
                        )
                        if (
                            discovered_ids
                            and embedding is not None
                            and settings.RETRIEVAL_DISCOVERY_EMBED_LIMIT
                        ):
                            embed_limit = min(
                                len(discovered_ids),
                                settings.RETRIEVAL_DISCOVERY_EMBED_LIMIT,
                            )
                            try:
                                async with asyncio.timeout(
                                    max(0, (work_deadline - clock()) * 0.75)
                                ):
                                    metrics = await process_embeddings(
                                        batch_size=embed_limit,
                                        max_issues=embed_limit,
                                        issue_ids=discovered_ids,
                                    )
                                    if metrics.failed or metrics.discarded:
                                        reason = "discovery_embedding_incomplete"
                            except TimeoutError:
                                reason = "discovery_embedding_timeout"
                        if discovered_ids:
                            snapshot = await local_retrieval(request, embedding)
    except TimeoutError:
        if snapshot is None:
            raise
        reason = "search_timeout"

    results = snapshot.results[: request.limit]
    if results:
        try:
            async with (
                asyncio.timeout_at(deadline),
                AsyncSessionLocal.begin() as session,
            ):
                await mark_issues_accessed(
                    session, [result.issue.id for result in results]
                )
        except TimeoutError:
            reason = reason or "search_timeout"
    discovered_results = {result.issue.id for result in results} & (
        set(discovered_ids) - initial_ids
    )
    source = "local"
    if discovered_results:
        source = (
            "github_discovery"
            if len(discovered_results) == len(results)
            else "local_plus_github"
        )
    snapshot.diagnostics.partial_reason = reason
    return RetrievalResponse(
        query=request.query,
        mode=request.mode,
        count=len(results),
        source=source,
        processing_ms=round((clock() - started) * 1000, 2),
        github_fallback_triggered=triggered,
        partial=reason is not None,
        results=results,
        diagnostics=snapshot.diagnostics,
    )
