import asyncio
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api.routes import auth, feedback
from app.config import settings
from app.database.connection import Base
from app.database.feedback import record_exposure
from app.database.feedback_models import (
    RecommendationFeedback,
    RecommendationItem,
    RecommendationRun,
)
from app.database.models import GitHubIssue
from app.database.retrieval import keyword_candidates
from app.main import app
from app.schemas.recommendation import RecommendationResponse
from app.schemas.retrieval import ConstrainedRetrievalRequest
from app.services.agent.provider import ProviderError, consume_llm_request
from app.services.github import GitHubClient
from app.telemetry import RequestTelemetry, current_telemetry
from scripts import cleanup
from scripts.day8_quality import graded_metrics
from scripts.evaluate_recommendations import seed

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def feedback_db(monkeypatch):
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("requires PostgreSQL with pgvector")
    schema = f"day8_feedback_{uuid4().hex}"
    engine = create_async_engine(url)
    scoped = engine.execution_options(schema_translate_map={None: schema})
    sessions = async_sessionmaker(scoped, expire_on_commit=False)
    try:
        async with scoped.begin() as db:
            await db.execute(CreateSchema(schema))
            await db.run_sync(Base.metadata.create_all)
        await seed(sessions, datetime.now(UTC))
        monkeypatch.setattr(auth, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(feedback, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(cleanup, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(cleanup, "engine", engine)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, sessions
    finally:
        async with engine.begin() as db:
            await db.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()


async def account(client):
    result = await client.post("/api/auth/sessions", json={})
    assert result.status_code == 201
    body = result.json()
    return body["user_id"], {"Authorization": f"Bearer {body['access_token']}"}


async def exposure(sessions, user_id, issue_id=1):
    now = datetime.now(UTC)
    payload = RecommendationResponse.model_validate(
        {
            "request_id": str(uuid4()),
            "ranking_method": "hybrid_retrieval",
            "partial": False,
            "processing_ms": 0,
            "limitations": [],
            "recommendations": [
                {
                    "issue_id": issue_id,
                    "number": issue_id,
                    "title": "FastAPI examples",
                    "url": "https://github.com/fixture/backend/issues/1",
                    "labels": [],
                    "repository": {
                        "id": 1,
                        "full_name": "fixture/backend",
                        "language": "Python",
                        "html_url": "https://github.com/fixture/backend",
                    },
                    "availability": {
                        "status": "verified_open_unassigned",
                        "checked_at": now,
                        "source": "github",
                    },
                    "ranking_method": "hybrid_retrieval",
                    "hybrid_rank": 1,
                    "issue_content_hash": "a" * 64,
                }
            ],
        }
    )
    async with sessions.begin() as db:
        return await record_exposure(db, user_id, payload, 1)


async def test_feedback_owner_update_delete_and_event_dedup(feedback_db):
    client, sessions = feedback_db
    owner, headers = await account(client)
    _, stranger = await account(client)
    served = await exposure(sessions, owner)
    item_id = str(served.recommendations[0].recommendation_item_id)
    assert served.recommendation_run_id is not None
    payload = {"recommendation_item_id": item_id, "feedback_type": "not_interested"}
    assert (await client.post("/api/feedback", json=payload)).status_code == 401
    assert (
        await client.post("/api/feedback", headers=stranger, json=payload)
    ).status_code == 404
    fake = await client.post(
        "/api/feedback",
        headers=headers,
        json={**payload, "recommendation_item_id": str(uuid4())},
    )
    assert (
        fake.status_code == 404
        and fake.json()["error"]["code"] == "feedback_target_not_found"
    )
    created = await client.post("/api/feedback", headers=headers, json=payload)
    assert created.status_code == 201
    feedback_id = created.json()["id"]
    url = f"/api/feedback/{feedback_id}"
    request = ConstrainedRetrievalRequest(
        query="FastAPI", for_recommendations=True, feedback_user_id=owner
    )
    async with sessions() as db:
        assert 1 not in [row.issue_id for row in await keyword_candidates(db, request)]
        unrelated = request.model_copy(update={"feedback_user_id": None})
        assert 1 in [row.issue_id for row in await keyword_candidates(db, unrelated)]
    assert (
        await client.patch(url, headers=stranger, json={"feedback_type": "helpful"})
    ).status_code == 404
    assert (await client.delete(url, headers=stranger)).status_code == 404
    assert (
        await client.post(
            "/api/feedback",
            headers=headers,
            json={**payload, "feedback_type": "helpful"},
        )
    ).status_code == 409
    updated = await client.patch(
        url, headers=headers, json={"feedback_type": "helpful", "reason": "good_scope"}
    )
    assert updated.status_code == 200
    assert (await client.get("/api/feedback/summary", headers=headers)).json() == [
        {"feedback_type": "helpful", "reason": "good_scope", "count": 1}
    ]
    async with sessions() as db:
        assert 1 in [row.issue_id for row in await keyword_candidates(db, request)]
    event = {**payload, "feedback_type": "opened_on_github"}
    first, second = await asyncio.gather(
        *[client.post("/api/feedback", headers=headers, json=event) for _ in range(2)]
    )
    assert {first.status_code, second.status_code} == {200, 201}
    assert first.json()["id"] == second.json()["id"]
    page = (await client.get("/api/feedback?limit=1", headers=headers)).json()
    assert page["has_more"] and len(page["items"]) == 1
    assert (await client.get("/api/feedback", headers=stranger)).json()["items"] == []
    assert (await client.delete(url, headers=headers)).status_code == 204
    assert (
        await client.delete("/api/auth/account", headers=headers)
    ).status_code == 204
    assert (await client.get("/api/feedback", headers=headers)).status_code == 401
    async with sessions() as db:
        for model in (RecommendationRun, RecommendationItem, RecommendationFeedback):
            assert await db.scalar(select(func.count()).select_from(model)) == 0


async def test_bookmark_retention_and_cleanup_history(feedback_db):
    client, sessions = feedback_db
    user, headers = await account(client)
    first = await exposure(sessions, user, 1)
    second = await exposure(sessions, user, 2)
    oldest = datetime.now(UTC) - timedelta(days=settings.FEEDBACK_RETENTION_DAYS + 2)
    async with sessions.begin() as db:
        await db.execute(update(RecommendationRun).values(created_at=oldest))
        await db.execute(update(GitHubIssue).values(last_accessed_at=oldest))
    item_id = first.recommendations[0].recommendation_item_id
    event = await client.post(
        "/api/feedback",
        headers=headers,
        json={"recommendation_item_id": str(item_id), "feedback_type": "bookmarked"},
    )
    assert event.status_code == 201
    await cleanup.run(apply_changes=True)
    async with sessions.begin() as db:
        assert await db.get(GitHubIssue, 1)
        assert await db.get(GitHubIssue, 2) is None
        assert await db.get(RecommendationRun, first.recommendation_run_id)
        assert await db.get(RecommendationRun, second.recommendation_run_id) is None
        await db.execute(delete(GitHubIssue).where(GitHubIssue.id == 1))
    async with sessions() as db:
        item = await db.get(RecommendationItem, item_id)
        assert item.snapshot["title"] and item.issue_content_hash == "a" * 64
        assert (
            await db.scalar(select(func.count()).select_from(RecommendationFeedback))
            == 1
        )


async def test_error_envelope_ip_limit_and_validation_privacy(monkeypatch):
    transport = httpx.ASGITransport(app=app, client=("198.51.100.81", 9800))
    monkeypatch.setattr(settings, "EXPENSIVE_REQUESTS_PER_MINUTE", 2)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/api/recommendations", json={"query": "help"})
        second = await client.post(
            "/api/agent/chat", json={"unexpected": "sensitive fixture"}
        )
        rate = await client.post(
            "/api/auth/sessions", json={}, headers={"X-Forwarded-For": "198.51.100.82"}
        )
    assert first.status_code == 401 and first.headers["WWW-Authenticate"] == "Bearer"
    assert second.status_code == 422 and "sensitive fixture" not in second.text
    assert rate.status_code == 429 and int(rate.headers["Retry-After"]) > 0
    assert all(
        response.headers["X-Request-ID"] == response.json()["error"]["request_id"]
        for response in (first, second, rate)
    )


async def test_github_rejects_foreign_origin_and_honors_bounded_retry_after():
    seen = []

    def actual(request):
        seen.append(request)
        return httpx.Response(503, headers={"Retry-After": "300"})

    async with GitHubClient() as github:
        await github.client.aclose()
        github.client = httpx.AsyncClient(
            base_url=settings.GITHUB_API_URL, transport=httpx.MockTransport(actual)
        )
        with pytest.raises(ValueError, match="origin"):
            await github._get("https://example.invalid/path")
        with pytest.raises(httpx.HTTPStatusError):
            await github._get("/test")
    assert len(seen) == 1


async def test_shared_llm_budget_limits_transport_attempts(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_MAX_LLM_REQUESTS", 2)
    usage = RequestTelemetry()
    token = current_telemetry.set(usage)
    try:
        consume_llm_request()
        consume_llm_request()
        with pytest.raises(ProviderError, match="budget"):
            consume_llm_request()
        assert usage.llm_requests == 2
    finally:
        current_telemetry.reset(token)


async def test_graded_metrics_keep_unjudged_candidates_distinct():
    result = graded_metrics([1, 2, 3], {"2": 3, "3": 0, "4": 2})
    assert result["precision_at_10_judged"] == 0.5
    assert result["unjudged_returned"] == 1
    assert result["judged_at_10"] == pytest.approx(2 / 3)
    assert result["recall_at_20_pool"] == 0.5


async def test_readiness_openapi_and_mount_safe_admission(monkeypatch):
    api = app.openapi()["paths"]
    assert {} in api["/api/agent/chat"]["post"]["security"]
    assert api["/api/profile"]["get"]["security"] == [{"HTTPBearer": []}]
    assert "200" in api["/api/feedback"]["post"]["responses"]
    assert api["/api/recommendations"]["post"]["security"] == [{"HTTPBearer": []}]
    monkeypatch.setattr(settings, "EXPENSIVE_REQUESTS_PER_MINUTE", 1)
    transport = httpx.ASGITransport(
        app=app, root_path="/backend", client=("198.51.100.90", 9000)
    )
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        denied = await client.post(
            "/backend/api/recommendations", json={"query": "FastAPI"}
        )
        limited = await client.get("/backend/api/issues/stats")
    assert denied.status_code == 401
    assert limited.status_code == 429 and limited.headers["Retry-After"]


async def test_readiness_private_catalog_and_private_cache_headers(
    feedback_db, monkeypatch
):
    from app.api.routes import memory
    from app.database.connection import get_db
    from app.database.repository import mark_repository_private

    client, sessions = feedback_db
    monkeypatch.setattr(memory, "AsyncSessionLocal", sessions)

    async def use_fixture_db():
        async with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = use_fixture_db
    try:
        _, headers = await account(client)
        profile = await client.get("/api/profile", headers=headers)
        conversation = await client.post(
            "/api/conversations", headers=headers, json={"title": "Readiness"}
        )
        assert profile.status_code == 200 and conversation.status_code == 201
        history = await client.get("/api/conversations", headers=headers)
        for response in (profile, conversation, history):
            assert response.headers["Cache-Control"] == "no-store"
        assert (await client.get("/api/issues/1")).status_code == 200
        async with sessions.begin() as db:
            await mark_repository_private(db, 1)
        assert (await client.get("/api/issues/1")).status_code == 404
        catalog = await client.get("/api/issues")
        assert all(item["repository_id"] != 1 for item in catalog.json())
        async with sessions() as db:
            rows = await keyword_candidates(
                db, ConstrainedRetrievalRequest(query="FastAPI")
            )
        assert not any(row.issue_id == 1 for row in rows)
    finally:
        app.dependency_overrides.pop(get_db)
