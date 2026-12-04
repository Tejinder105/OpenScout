import asyncio

import httpx
from fastapi import APIRouter, Depends

from app.api.boundary import ApplicationError
from app.api.routes.auth import authenticated
from app.config import settings
from app.schemas.retrieval import RetrievalRequest, RetrievalResponse
from app.schemas.search import SearchRequest, SearchResponse
from app.services.embeddings import EmbeddingError
from app.services.github import (
    GitHubBudgetExceeded,
    GitHubIncompleteSearchError,
    GitHubRateLimitError,
    GitHubRequestBudget,
    github_request_budget,
)
from app.services.retrieval import retrieve_issues
from app.services.search import search_issues

router = APIRouter(
    prefix="/api/search",
    tags=["GitHub Issues"],
    max_body_size=16 * 1024,
    dependencies=[Depends(authenticated)] if settings.CATALOG_AUTH_REQUIRED else [],
)


@router.post("/retrieve", response_model=RetrievalResponse)
async def retrieve(request: RetrievalRequest) -> RetrievalResponse:
    token = github_request_budget.set(
        GitHubRequestBudget(settings.SEARCH_MAX_GITHUB_REQUESTS)
    )
    try:
        return await retrieve_issues(request)
    except TimeoutError as exc:
        raise ApplicationError(504, "retrieval_timeout", "Search timed out.") from exc
    except EmbeddingError as exc:
        raise ApplicationError(
            503, "embedding_unavailable", "Query embedding is unavailable."
        ) from exc
    finally:
        github_request_budget.reset(token)


@router.post("", response_model=SearchResponse, include_in_schema=False)
@router.post("/issues", response_model=SearchResponse)
async def search(request: SearchRequest) -> SearchResponse:
    token = github_request_budget.set(
        GitHubRequestBudget(settings.SEARCH_MAX_GITHUB_REQUESTS)
    )
    try:
        async with asyncio.timeout(settings.RETRIEVAL_TIMEOUT_SECONDS):
            return await search_issues(request)
    except TimeoutError as exc:
        raise ApplicationError(
            504, "github_timeout", "GitHub search timed out."
        ) from exc
    except GitHubRateLimitError as exc:
        raise ApplicationError(
            429,
            "github_rate_limited",
            "GitHub API rate limit reached. Try again later.",
            headers={"Retry-After": str(exc.retry_seconds)}
            if exc.retry_seconds is not None
            else None,
        ) from exc
    except GitHubBudgetExceeded as exc:
        raise ApplicationError(
            503, "github_budget_exhausted", "GitHub search reached its request budget."
        ) from exc
    except (GitHubIncompleteSearchError, httpx.HTTPError) as exc:
        raise ApplicationError(
            502, "github_unavailable", "GitHub search is unavailable. Try again later."
        ) from exc
    finally:
        github_request_budget.reset(token)
