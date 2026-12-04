from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Response
from sqlalchemy import func, select

from app.api.boundary import ApplicationError
from app.api.routes.auth import Authenticated
from app.database.connection import AsyncSessionLocal
from app.database.feedback import (
    FeedbackConflict,
    FeedbackMissing,
    add_feedback,
    owned_feedback,
    update_feedback,
)
from app.database.feedback_models import RecommendationFeedback
from app.schemas.feedback import (
    FeedbackCreate,
    FeedbackPage,
    FeedbackPatch,
    FeedbackReasonCount,
    FeedbackView,
)

router = APIRouter(prefix="/api/feedback", tags=["Feedback"], max_body_size=8 * 1024)


def feedback_error(exc: FeedbackConflict | FeedbackMissing):
    if isinstance(exc, FeedbackMissing):
        return ApplicationError(
            404,
            "feedback_target_not_found",
            "The feedback or recommendation item was not found.",
        )
    return ApplicationError(409, "feedback_conflict", str(exc))


@router.post("", status_code=201, response_model=FeedbackView)
async def create(payload: FeedbackCreate, response: Response, identity: Authenticated):
    try:
        async with AsyncSessionLocal.begin() as db:
            row, created = await add_feedback(db, identity.user_id, payload)
            view = FeedbackView.model_validate(row)
    except (FeedbackMissing, FeedbackConflict) as exc:
        raise feedback_error(exc) from None
    response.status_code = 201 if created else 200
    response.headers["Cache-Control"] = "no-store"
    return view


@router.get("", response_model=FeedbackPage)
async def history(
    identity: Authenticated,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
):
    async with AsyncSessionLocal() as db:
        rows = list(
            await db.scalars(
                select(RecommendationFeedback)
                .where(RecommendationFeedback.user_id == identity.user_id)
                .order_by(
                    RecommendationFeedback.created_at.desc(),
                    RecommendationFeedback.id.desc(),
                )
                .offset(offset)
                .limit(limit + 1)
            )
        )
    response.headers["Cache-Control"] = "no-store"
    return FeedbackPage(
        items=[FeedbackView.model_validate(row) for row in rows[:limit]],
        limit=limit,
        offset=offset,
        has_more=len(rows) > limit,
    )


@router.get("/summary", response_model=list[FeedbackReasonCount])
async def summary(identity: Authenticated, response: Response):
    feedback = RecommendationFeedback
    async with AsyncSessionLocal() as db:
        rows = await db.execute(
            select(feedback.feedback_type, feedback.reason, func.count().label("count"))
            .where(feedback.user_id == identity.user_id, feedback.slot == "explicit")
            .group_by(feedback.feedback_type, feedback.reason)
            .order_by(func.count().desc(), feedback.feedback_type, feedback.reason)
            .limit(100)
        )
        result = [FeedbackReasonCount.model_validate(row._mapping) for row in rows]
    response.headers["Cache-Control"] = "no-store"
    return result


@router.patch("/{feedback_id}", response_model=FeedbackView)
async def edit(
    feedback_id: UUID,
    payload: FeedbackPatch,
    response: Response,
    identity: Authenticated,
):
    try:
        async with AsyncSessionLocal.begin() as db:
            row = await update_feedback(db, identity.user_id, feedback_id, payload)
            view = FeedbackView.model_validate(row)
    except (FeedbackMissing, FeedbackConflict) as exc:
        raise feedback_error(exc) from None
    response.headers["Cache-Control"] = "no-store"
    return view


@router.delete("/{feedback_id}", status_code=204)
async def remove(feedback_id: UUID, identity: Authenticated):
    try:
        async with AsyncSessionLocal.begin() as db:
            await db.delete(await owned_feedback(db, identity.user_id, feedback_id))
    except FeedbackMissing as exc:
        raise feedback_error(exc) from None
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
