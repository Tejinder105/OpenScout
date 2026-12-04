import json
import logging
from math import ceil
from time import monotonic
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from app.config import settings
from app.schemas.errors import ErrorEnvelope, ErrorInfo
from app.services.github import github_http_client
from app.services.memory.privacy import redact
from app.telemetry import RequestTelemetry, current_telemetry

logger = logging.getLogger(__name__)

ERRORS = {
    400: ("invalid_request", "The request could not be parsed."),
    401: ("authentication_required", "A valid bearer session is required."),
    403: ("access_denied", "Access denied."),
    404: ("not_found", "The requested resource is unavailable."),
    409: ("conflict", "The request conflicts with current application state."),
    413: ("body_too_large", "The request exceeded the body size limit."),
    422: ("validation_failed", "The request contains invalid fields."),
    429: ("rate_limited", "The request limit was reached."),
    500: ("internal_error", "The request could not be completed."),
    502: ("upstream_unavailable", "An upstream service is unavailable."),
    503: ("service_unavailable", "The service is temporarily unavailable."),
    504: ("upstream_timeout", "The request reached its time limit."),
}


class ApplicationError(HTTPException):
    def __init__(self, status: int, code: str, message: str, headers=None):
        super().__init__(status, message, headers=headers)
        self.code = code


def error_info(
    status: int, request_id: str, message: str | None = None, code: str | None = None
):
    default_code, default_message = ERRORS.get(
        status, ("request_failed", "The request could not be completed.")
    )
    return ErrorInfo(
        code=code or default_code,
        message=message or default_message,
        request_id=request_id,
        retryable=status in {429, 502, 503, 504},
    )


def failure(request: Request, status: int, *, code=None, message=None, headers=None):
    code_and_message = error_info(status, request.state.request_id, message, code)
    body = ErrorEnvelope(error=code_and_message, detail=code_and_message.message)
    return JSONResponse(
        body.model_dump(), status, {"Cache-Control": "no-store", **(headers or {})}
    )


async def http_error_handler(request: Request, exc: StarletteHTTPException):
    message = redact(exc.detail) if isinstance(exc.detail, str) else None
    if exc.status_code >= 500 and not isinstance(exc, ApplicationError):
        message = None
    return failure(
        request,
        exc.status_code,
        code=getattr(exc, "code", None),
        message=message,
        headers=exc.headers,
    )


async def validation_error_handler(request: Request, exc: RequestValidationError):
    return failure(request, 422)


EXPENSIVE_PATHS = {
    "/api/search",
    "/api/search/issues",
    "/api/search/retrieve",
    "/api/agent/chat",
    "/api/recommendations",
    "/api/auth/sessions",
    "/api/auth/github",
}


class RequestBoundary(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        self.peers = {}
        self.window_end = 0.0
        self.in_flight = 0

    async def dispatch(self, request, call_next):
        now = monotonic()
        request.state.request_id = str(uuid4())
        measured = RequestTelemetry()
        ctx = current_telemetry.set(measured)
        github_ctx = github_http_client.set(
            getattr(request.app.state, "github_http", None)
        )
        path = request.scope["path"]
        root_path = request.scope.get("root_path", "").rstrip("/")
        if root_path and path.startswith(root_path + "/"):
            path = path[len(root_path) :]
        path = path.rstrip("/")
        expensive = (request.method == "POST" and path in EXPENSIVE_PATHS) or (
            request.method == "GET"
            and (path == "/api/issues" or path.startswith("/api/issues/"))
        )
        admitted = False
        try:
            if expensive:
                if now >= self.window_end:
                    self.window_end = now + 60
                    self.peers.clear()
                peer = request.client.host if request.client else "unknown"
                if len(self.peers) >= 4096 and peer not in self.peers:
                    peer = "overflow"
                count = self.peers.get(peer, 0)
                if count >= settings.EXPENSIVE_REQUESTS_PER_MINUTE:
                    response = failure(
                        request,
                        429,
                        headers={
                            "Retry-After": str(max(1, ceil(self.window_end - now)))
                        },
                    )
                elif self.in_flight >= settings.EXPENSIVE_REQUESTS_IN_FLIGHT:
                    response = failure(
                        request,
                        429,
                        code="concurrency_limited",
                        headers={"Retry-After": "1"},
                    )
                else:
                    self.peers[peer] = count + 1
                    self.in_flight += 1
                    admitted = True
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except SQLAlchemyError as exc:
            logger.warning(
                "database_failure request_id=%s type=%s",
                request.state.request_id,
                type(exc).__name__,
            )
            response = failure(request, 503, code="database_unavailable")
        except Exception as exc:  # noqa: BLE001 — response boundary for unanticipated failures
            logger.error(
                "unexpected_failure request_id=%s type=%s",
                request.state.request_id,
                type(exc).__name__,
            )
            response = failure(request, 500)
        finally:
            if admitted:
                self.in_flight -= 1
            current_telemetry.reset(ctx)
            github_http_client.reset(github_ctx)

        response.headers.setdefault("X-Request-ID", request.state.request_id)
        if "authorization" in request.headers:
            response.headers["Cache-Control"] = "no-store"
        route = request.scope.get("route")
        logger.info(
            "http_request %s",
            json.dumps(
                {
                    "request_id": response.headers["X-Request-ID"],
                    "method": request.method,
                    "route": getattr(route, "path", "<unmatched>"),
                    "status": response.status_code,
                    "duration_ms": round((monotonic() - now) * 1000, 2),
                    **vars(measured),
                }
            ),
        )
        return response
