from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.routes.agent import router as agent_router
from app.api.routes.auth import router as auth_router
from app.api.routes.issues import router as issues_router
from app.api.routes.memory import conversation_router, profile_router
from app.api.routes.search import router as search_router
from app.config import settings
from app.database.connection import engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await engine.dispose()


app = FastAPI(
    title=settings.APP_NAME,
    description="AI-powered open-source contribution finder",
    version="0.1.0",
    lifespan=lifespan,
)
app.include_router(issues_router)
app.include_router(search_router)
app.include_router(agent_router)
app.include_router(auth_router)
app.include_router(profile_router)
app.include_router(conversation_router)


@app.get("/")
async def root():
    return {
        "message": "Welcome to OpenScout",
        "version": "0.1.0",
    }


@app.get("/health")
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
