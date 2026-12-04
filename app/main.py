import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.boundary import (
    ErrorEnvelope,
    RequestBoundary,
    http_error_handler,
    validation_error_handler,
)
from app.api.routes.agent import router as agent_router
from app.api.routes.auth import router as auth_router
from app.api.routes.feedback import router as feedback_router
from app.api.routes.issues import router as issues_router
from app.api.routes.memory import conversation_router, profile_router
from app.api.routes.recommendations import router as recommendation_router
from app.api.routes.search import router as search_router
from app.config import settings
from app.database.connection import engine
from app.services.github import make_http_client


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=logging.INFO)
    for library in ("httpx", "httpx2", "httpcore", "openai"):
        logging.getLogger(library).setLevel(logging.WARNING)
    try:
        async with make_http_client() as client:
            app.state.github_http = client
            yield
    finally:
        await engine.dispose()


app = FastAPI(
    title=settings.APP_NAME,
    description="AI-powered open-source contribution finder",
    version="0.1.0",
    lifespan=lifespan,
    responses={code: {"model": ErrorEnvelope} for code in (401, 422, 429, 503)},
)
app.add_middleware(RequestBoundary)
app.add_exception_handler(StarletteHTTPException, http_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.include_router(issues_router)
app.include_router(search_router)
app.include_router(agent_router)
app.include_router(auth_router)
app.include_router(profile_router)
app.include_router(conversation_router)
app.include_router(recommendation_router)
app.include_router(feedback_router)


@app.get("/")
async def root():
    return {
        "message": "Welcome to OpenScout",
        "version": "0.1.0",
    }


@app.get("/health")
@app.get("/ready")
async def health():
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))

        return {
            "status": "healthy",
            "database": "connected",
        }

    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=503,
            detail="Database unavailable",
        ) from exc


@app.get("/live")
async def liveness():
    return {"status": "healthy"}
