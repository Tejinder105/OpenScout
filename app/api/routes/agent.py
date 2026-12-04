from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Response

from app.api.boundary import error_info
from app.api.routes.auth import Identity, optional_identity, unauthorized
from app.api.routes.memory import http_error
from app.config import settings
from app.database.memory import MemoryConflict, MissingRecord
from app.schemas.agent import AgentRequest, AgentResponse
from app.schemas.errors import ErrorEnvelope
from app.schemas.memory import ChatResponse
from app.services.agent.runner import run_agent
from app.services.memory.chat import chat_with_memory

router = APIRouter(prefix="/api/agent", tags=["Agent"], max_body_size=64 * 1024)


@router.post(
    "/chat",
    response_model=ChatResponse | AgentResponse,
    responses={
        409: {"model": ErrorEnvelope},
        413: {"model": ErrorEnvelope},
        503: {
            "model": ChatResponse | AgentResponse | ErrorEnvelope,
            "description": "Agent or backend unavailable",
        },
    },
    openapi_extra={"security": [{}]},
)
async def chat(
    request: AgentRequest,
    response: Response,
    identity: Annotated[Identity | None, Depends(optional_identity)],
    idempotency_key: Annotated[
        str | None, Header(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_.:-]+$")
    ] = None,
) -> AgentResponse:
    if identity is None:
        if (
            not settings.ANONYMOUS_AGENT_ENABLED
            or request.conversation_id is not None
            or idempotency_key is not None
        ):
            raise unauthorized()
        if len(request.message) > 2000:
            raise HTTPException(
                422, "Anonymous messages are limited to 2,000 characters."
            )
        result = await run_agent(request)
    else:
        if request.conversation:
            raise HTTPException(
                422, "Use the authenticated conversation ID to supply chat history."
            )
        try:
            result = await chat_with_memory(identity.user_id, request, idempotency_key)
        except (MissingRecord, MemoryConflict) as exc:
            raise http_error(exc) from None
        response.headers["Cache-Control"] = "no-store"

    if result.status == "error":
        response.status_code = 503
        result = result.model_copy(
            update={
                "error": error_info(
                    503,
                    result.request_id,
                    result.message,
                    "agent_unavailable",
                )
            }
        )
    response.headers["X-Request-ID"] = result.request_id
    return result
