import httpx
from fastapi import APIRouter, HTTPException, status

from app.schemas.search import SearchRequest, SearchResponse
from app.services.github import GitHubIncompleteSearchError, GitHubRateLimitError
from app.services.search import search_issues

router = APIRouter(prefix="/api/search", tags=["GitHub Issues"])


@router.post("", response_model=SearchResponse, include_in_schema=False)
@router.post("/issues", response_model=SearchResponse)
async def search(request: SearchRequest) -> SearchResponse:
    try:
        return await search_issues(request)
    except GitHubRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="GitHub API rate limit reached. Try again later.",
        ) from exc
    except (GitHubIncompleteSearchError, httpx.HTTPError) as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="GitHub search is unavailable. Try again later.",
        ) from exc
