from fastapi import APIRouter, Request, Response
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.api.boundary import ApplicationError
from app.api.routes.auth import Authenticated
from app.api.routes.memory import http_error
from app.database.memory import MissingRecord
from app.schemas.recommendation import RecommendationResponse
from app.schemas.recommendation_request import RecommendationRequest
from app.services.embeddings import EmbeddingError
from app.services.memory.merge import PreferenceConflict
from app.services.recommendation.pipeline import recommend

router = APIRouter(
    prefix="/api/recommendations", tags=["Recommendations"], max_body_size=32 * 1024
)


@router.post("", response_model=RecommendationResponse)
async def recommendations(
    request: RecommendationRequest,
    response: Response,
    identity: Authenticated,
    http_request: Request,
):
    response.headers["Cache-Control"] = "no-store"
    try:
        return await recommend(
            identity.user_id,
            request,
            save_exposure=True,
            request_id=http_request.state.request_id,
        )
    except (MissingRecord, PreferenceConflict, ValidationError) as exc:
        raise http_error(exc) from None
    except SQLAlchemyError:
        raise ApplicationError(
            503, "database_unavailable", "Recommendation data is currently unavailable."
        ) from None
    except EmbeddingError:
        raise ApplicationError(
            503,
            "embedding_unavailable",
            "Recommendation retrieval is temporarily unavailable.",
        ) from None
