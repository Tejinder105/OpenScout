import logging
from dataclasses import dataclass

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.embeddings import (
    IssueForEmbedding,
    embedding_counts,
    ensure_issue_hash,
    select_embedding_batch,
    store_issue_embedding,
)
from app.services.embeddings import (
    EmbeddingError,
    ModelInitializationError,
    embedding_service,
    run_inference,
)

logger = logging.getLogger(__name__)


@dataclass
class EmbeddingMetrics:
    selected: int = 0
    generated: int = 0
    stored: int = 0
    reused: int = 0
    discarded: int = 0
    failed: int = 0


def _generate_embeddings(issues: list[IssueForEmbedding]):
    inputs = [(issue.title, issue.body) for issue in issues]
    try:
        return embedding_service.embed_issues(inputs)
    except ModelInitializationError:
        raise
    except EmbeddingError:
        if len(inputs) == 1:
            logger.exception("Embedding failed for issue %s", issues[0].id)
            return [None]

    vectors = []
    for issue, issue_input in zip(issues, inputs, strict=True):
        try:
            vectors.append(embedding_service.embed_issues([issue_input])[0])
        except EmbeddingError:
            logger.exception("Embedding failed for issue %s", issue.id)
            vectors.append(None)
    return vectors


async def process_embeddings(
    *,
    batch_size: int,
    max_issues: int | None = None,
    dry_run: bool = False,
    issue_ids: list[int] | None = None,
) -> EmbeddingMetrics:
    if batch_size < 1 or (max_issues is not None and max_issues < 1):
        raise ValueError("Batch size and processing limit must be positive")

    metrics = EmbeddingMetrics()
    model_identity = settings.embedding_model_identity
    if issue_ids is None or dry_run:
        async with AsyncSessionLocal() as session:
            counts = await embedding_counts(
                session, model_identity, issue_ids=issue_ids
            )
        metrics.reused = counts.valid
    if dry_run:
        pending = counts.missing + counts.stale
        metrics.selected = (
            min(pending, max_issues) if max_issues is not None else pending
        )
        return metrics

    after_id = None
    while max_issues is None or metrics.selected < max_issues:
        limit = (
            batch_size
            if max_issues is None
            else min(batch_size, max_issues - metrics.selected)
        )
        prepared = []
        async with AsyncSessionLocal.begin() as session:
            issues = await select_embedding_batch(
                session,
                model_identity,
                limit,
                after_id,
                issue_ids=issue_ids,
            )
            if not issues:
                break
            after_id = issues[-1].id
            metrics.selected += len(issues)
            for issue in issues:
                content_hash = await ensure_issue_hash(session, issue)
                if content_hash is None:
                    metrics.discarded += 1
                else:
                    prepared.append((issue, content_hash))
        if not prepared:
            continue

        try:
            vectors = await run_inference(
                _generate_embeddings,
                [issue for issue, _ in prepared],
            )
        except ModelInitializationError:
            logger.exception("Embedding worker could not initialize the model")
            metrics.failed += len(prepared)
            break

        stored = 0
        async with AsyncSessionLocal.begin() as session:
            for (issue, content_hash), vector in zip(prepared, vectors, strict=True):
                if vector is None:
                    metrics.failed += 1
                    continue
                metrics.generated += 1
                if await store_issue_embedding(
                    session,
                    issue,
                    content_hash,
                    model_identity,
                    vector.tolist(),
                ):
                    stored += 1
                else:
                    metrics.discarded += 1
        metrics.stored += stored
    return metrics
