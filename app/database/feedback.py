import json
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.feedback_models import (
    RecommendationFeedback,
    RecommendationItem,
    RecommendationRun,
)
from app.schemas.feedback import ENGAGEMENT_TYPES, FeedbackCreate, FeedbackPatch
from app.schemas.recommendation import RecommendationResponse
from app.services.memory.privacy import redact


class FeedbackMissing(LookupError):
    pass


class FeedbackConflict(ValueError):
    pass


def configuration_version() -> str:
    fields = {
        name: getattr(settings, name)
        for name in type(settings).model_fields
        if name.startswith(
            (
                "RETRIEVAL_",
                "RANK_WEIGHT_",
                "RERANK_",
                "VERIFICATION_",
                "RECOMMENDATION_",
                "FEEDBACK_",
            )
        )
    }
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


async def record_exposure(
    db: AsyncSession,
    user_id: UUID,
    response: RecommendationResponse,
    profile_version: int,
    conversation_id: UUID | None = None,
) -> RecommendationResponse:
    run_id = uuid4()
    db.add(
        RecommendationRun(
            id=run_id,
            user_id=user_id,
            conversation_id=conversation_id,
            request_id=response.request_id,
            profile_version=profile_version,
            ranking_method=response.ranking_method,
            model=settings.RERANK_MODEL
            if response.ranking_method == "personalized_llm"
            else None,
            config_version=configuration_version(),
        )
    )
    await db.flush()
    items = []
    for rank, issue in enumerate(response.recommendations, 1):
        if issue.issue_content_hash is None:
            raise RuntimeError("An exposed issue must have a verified content hash")
        item_id = uuid4()
        db.add(
            RecommendationItem(
                id=item_id,
                run_id=run_id,
                github_issue_id=issue.issue_id,
                displayed_rank=rank,
                match_score=issue.overall_match_score,
                issue_content_hash=issue.issue_content_hash,
                verification_status=issue.availability.status,
                verified_at=issue.availability.checked_at,
                snapshot={
                    "title": redact(issue.title)[:250],
                    "repository": issue.repository.full_name,
                    "url": issue.url,
                    "language": issue.repository.language,
                    "labels": [redact(label)[:80] for label in issue.labels[:12]],
                },
            )
        )
        items.append(issue.model_copy(update={"recommendation_item_id": item_id}))
    await db.flush()
    return response.model_copy(
        update={"recommendation_run_id": run_id, "recommendations": items}
    )


def feedback_for_issue(issue_id, *, feedback_type: str, user_id: UUID | None = None):
    query = (
        select(1)
        .select_from(RecommendationFeedback)
        .join(
            RecommendationItem,
            RecommendationItem.id == RecommendationFeedback.recommendation_item_id,
        )
        .where(
            RecommendationItem.github_issue_id == issue_id,
            RecommendationFeedback.feedback_type == feedback_type,
        )
    )
    if user_id is not None:
        query = query.where(RecommendationFeedback.user_id == user_id)
    return query.exists()


def safe_field(value: str | None) -> str | None:
    return redact(value) if value is not None else None


async def add_feedback(db: AsyncSession, user_id: UUID, payload: FeedbackCreate):
    owner = await db.scalar(
        select(RecommendationRun.user_id)
        .join(RecommendationItem, RecommendationItem.run_id == RecommendationRun.id)
        .where(
            RecommendationItem.id == payload.recommendation_item_id,
            RecommendationRun.user_id == user_id,
        )
    )
    if owner is None:
        raise FeedbackMissing
    event = payload.feedback_type in ENGAGEMENT_TYPES
    slot = payload.feedback_type if event else "explicit"
    stmt = (
        insert(RecommendationFeedback)
        .values(
            user_id=user_id,
            recommendation_item_id=payload.recommendation_item_id,
            slot=slot,
            feedback_type=payload.feedback_type,
            reason=safe_field(payload.reason),
            comment=safe_field(payload.comment),
        )
        .on_conflict_do_nothing(constraint="uq_recommendation_feedback_slot")
        .returning(RecommendationFeedback)
    )
    inserted = await db.scalar(stmt)
    if inserted is not None:
        return inserted, True
    row = await db.scalar(
        select(RecommendationFeedback)
        .where(
            RecommendationFeedback.user_id == user_id,
            RecommendationFeedback.recommendation_item_id
            == payload.recommendation_item_id,
            RecommendationFeedback.slot == slot,
        )
        .with_for_update()
    )
    if row is None:
        raise FeedbackMissing
    if not event and (row.feedback_type, row.reason, row.comment) != (
        payload.feedback_type,
        safe_field(payload.reason),
        safe_field(payload.comment),
    ):
        raise FeedbackConflict("Update the existing explicit feedback with PATCH.")
    return row, False


async def owned_feedback(db: AsyncSession, user_id: UUID, feedback_id: UUID):
    row = await db.scalar(
        select(RecommendationFeedback)
        .where(
            RecommendationFeedback.id == feedback_id,
            RecommendationFeedback.user_id == user_id,
        )
        .with_for_update()
    )
    if row is None:
        raise FeedbackMissing
    return row


async def update_feedback(
    db: AsyncSession, user_id: UUID, feedback_id: UUID, payload: FeedbackPatch
):
    row = await owned_feedback(db, user_id, feedback_id)
    if row.slot != "explicit":
        raise FeedbackConflict("Engagement events cannot be edited.")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, field, safe_field(value))
    row.updated_at = func.now()
    await db.flush()
    await db.refresh(row)
    return row
