import asyncio
import os
from datetime import UTC, datetime
from threading import Event
from uuid import uuid4

import numpy as np
import pytest
import pytest_asyncio
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api.routes.issues import issue_stats
from app.config import settings
from app.database.connection import Base
from app.database.embeddings import select_embedding_batch, valid_embedding
from app.database.models import GitHubIssue, Repository
from app.database.repository import upsert_issues
from app.database.retrieval import keyword_candidates, semantic_candidates
from app.schemas.issue import IssueData, RepositoryData
from app.schemas.retrieval import RetrievalRequest
from app.services import embedding_pipeline, retrieval, search
from app.services.embeddings import EmbeddingError
from app.utils.hashing import generate_content_hash

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"),
    reason="requires a PostgreSQL database with pgvector",
)


@pytest_asyncio.fixture
async def sessions(monkeypatch):
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    schema = f"embedding_test_{uuid4().hex}"
    scoped = engine.execution_options(schema_translate_map={None: schema})
    sessions = async_sessionmaker(scoped, expire_on_commit=False)
    try:
        async with scoped.begin() as connection:
            await connection.execute(CreateSchema(schema))
            await connection.run_sync(Base.metadata.create_all)
        monkeypatch.setattr(embedding_pipeline, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(retrieval, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(search, "AsyncSessionLocal", sessions)
        async with sessions.begin() as session:
            session.add(
                Repository(
                    id=1, full_name="test/project", html_url="https://example.org"
                )
            )
        yield sessions
    finally:
        async with engine.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()


def issue(issue_id, title, *, body="", state="open", assigned=False, comments=0):
    return IssueData(
        id=issue_id,
        repository_id=1,
        number=issue_id,
        title=title,
        body=body,
        state=state,
        assigned=assigned,
        comments=comments,
        labels=[],
        html_url="https://example.org",
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )


def sample_vector(title):
    return np.eye(1, 384, 0 if title.startswith("Compiler") else 1, dtype=np.float32)[0]


@pytest.mark.asyncio
async def test_vector_storage_coverage_and_invalidation(sessions, monkeypatch):
    calls = []

    def embed(inputs):
        calls.append([title for title, _ in inputs])
        return [sample_vector(title) for title, _ in inputs]

    monkeypatch.setattr(embedding_pipeline.embedding_service, "embed_issues", embed)
    async with sessions.begin() as session:
        await upsert_issues(
            session,
            [
                issue(1, "Compiler crash", body="Crash at startup"),
                issue(2, "Color picker"),
                issue(3, "Closed", state="closed"),
                issue(4, "Assigned", assigned=True),
                issue(5, "Compiler template crash"),
            ],
        )
        await session.execute(
            update(GitHubIssue).where(GitHubIssue.id == 1).values(content_hash=None),
        )

    dry = await embedding_pipeline.process_embeddings(
        batch_size=2, max_issues=1, dry_run=True
    )
    assert (dry.selected, dry.stored, calls) == (1, 0, [])
    first = await embedding_pipeline.process_embeddings(batch_size=2, max_issues=2)
    assert (first.selected, first.generated, first.stored) == (2, 2, 2)
    rest = await embedding_pipeline.process_embeddings(batch_size=2)
    assert (rest.selected, rest.stored, rest.reused) == (1, 1, 2)
    repeat = await embedding_pipeline.process_embeddings(batch_size=2)
    assert (repeat.selected, repeat.generated, repeat.reused) == (0, 0, 3)
    assert calls == [["Compiler crash", "Color picker"], ["Compiler template crash"]]

    identity = settings.embedding_model_identity
    async with sessions.begin() as session:
        row = (
            await session.execute(
                select(
                    GitHubIssue.embedding,
                    GitHubIssue.embedding_model,
                    GitHubIssue.embedding_content_hash,
                    GitHubIssue.content_hash,
                    GitHubIssue.embedded_at,
                ).where(GitHubIssue.id == 1),
            )
        ).one()
        assert len(row.embedding) == 384
        assert np.linalg.norm(row.embedding) == pytest.approx(1)
        assert row.embedding_model == identity
        assert (
            row.embedding_content_hash
            == row.content_hash
            == generate_content_hash(
                "Compiler crash",
                "Crash at startup",
            )
        )
        assert row.embedded_at.utcoffset() == UTC.utcoffset(None)
        distance = GitHubIssue.embedding.cosine_distance(row.embedding)
        neighbors = await session.scalars(
            select(GitHubIssue.id)
            .where(valid_embedding(identity), GitHubIssue.id != 1)
            .order_by(distance),
        )
        assert neighbors.all() == [5, 2]
        await upsert_issues(
            session,
            [
                issue(1, "Compiler crash", body="Crash when resuming"),
                issue(2, "Color picker", comments=1),
            ],
        )
        stats = await issue_stats(session)
        assert stats["total_issues"] == 5
        assert stats["unassigned_open_issues"] == 3
        assert stats["embeddings"] == {
            "valid": 2,
            "missing": 0,
            "stale": 1,
            "coverage_percent": 66.67,
            "model": identity,
            "dimensions": 384,
        }

    refresh = await embedding_pipeline.process_embeddings(batch_size=2)
    assert (refresh.selected, refresh.stored, calls[-1]) == (1, 1, ["Compiler crash"])
    async with sessions() as session:
        changed_model = await select_embedding_batch(
            session, f"{identity}-new", 10, None
        )
        assert [row.id for row in changed_model] == [1, 2, 5]


@pytest.mark.asyncio
async def test_races_and_failed_items_are_retried_next_run(sessions, monkeypatch):
    started = Event()
    resume = Event()

    def embed(inputs):
        if any(title == "Unembeddable" for title, _ in inputs):
            raise EmbeddingError("test inference failure")
        if inputs[0][1] == "old":
            started.set()
            assert resume.wait(10)
        return [sample_vector(title) for title, _ in inputs]

    monkeypatch.setattr(embedding_pipeline.embedding_service, "embed_issues", embed)
    async with sessions.begin() as session:
        await upsert_issues(
            session,
            [
                issue(1, "Compiler", body="old"),
                issue(2, "Closing"),
                issue(3, "Assigning"),
                issue(4, "Unembeddable"),
                issue(5, "Healthy"),
            ],
        )

    processing = asyncio.create_task(
        embedding_pipeline.process_embeddings(batch_size=3)
    )
    try:
        assert await asyncio.to_thread(started.wait, 5)
        async with sessions.begin() as session:
            await upsert_issues(
                session,
                [
                    issue(1, "Compiler", body="new"),
                    issue(2, "Closing", state="closed"),
                    issue(3, "Assigning", assigned=True),
                ],
            )
    finally:
        resume.set()
        result = await processing
    assert (result.selected, result.stored, result.discarded, result.failed) == (
        5,
        1,
        3,
        1,
    )

    async with sessions() as session:
        pending = await select_embedding_batch(
            session, settings.embedding_model_identity, 10, None
        )
        assert [row.id for row in pending] == [1, 4]
    retry = await embedding_pipeline.process_embeddings(batch_size=3)
    assert (retry.selected, retry.stored, retry.failed) == (2, 1, 1)


@pytest.mark.asyncio
async def test_retrieval_postgres_filters_staleness_and_keyword_weight(
    sessions, monkeypatch
):
    async with sessions.begin() as session:
        await session.execute(update(Repository).values(language="Python", stars=500))
        await upsert_issues(
            session,
            [
                issue(1, "FastAPI SQLAlchemy pgvector asyncpg OAuth").model_copy(
                    update={"labels": ["help wanted"]}
                ),
                issue(
                    2, "Compiler", body="FastAPI SQLAlchemy pgvector asyncpg OAuth"
                ).model_copy(update={"labels": ["help wanted"]}),
                issue(3, "FastAPI closed", state="closed"),
                issue(4, "FastAPI assigned", assigned=True),
                issue(5, "FastAPI internal").model_copy(
                    update={"labels": ["help wanted", "internal"]}
                ),
                issue(6, "FastAPI missing").model_copy(
                    update={"labels": ["help wanted"]}
                ),
                issue(7, "FastAPI stale").model_copy(
                    update={"labels": ["help wanted"]}
                ),
                issue(8, "FastAPI old model").model_copy(
                    update={"labels": ["help wanted"]}
                ),
            ],
        )
        await session.execute(
            update(GitHubIssue)
            .where(GitHubIssue.id != 6)
            .values(
                embedding=sample_vector("Compiler").tolist(),
                embedding_model=settings.embedding_model_identity,
                embedding_content_hash=GitHubIssue.content_hash,
            ),
        )
        await session.execute(
            update(GitHubIssue)
            .where(GitHubIssue.id == 2)
            .values(
                embedding=[0.8, 0.6] + [0.0] * 382,
            )
        )
        await session.execute(
            update(GitHubIssue)
            .where(GitHubIssue.id == 7)
            .values(
                embedding_content_hash="0" * 64,
            )
        )
        await session.execute(
            update(GitHubIssue).where(GitHubIssue.id == 8).values(embedding_model="old")
        )

    request = RetrievalRequest(
        query="SQLAlchemy pgvector asyncpg OAuth",
        language="python",
        repository="TEST/Project",
        required_labels=["help wanted"],
        excluded_labels=["internal"],
        min_stars=500,
    )
    probe = sample_vector("Compiler").tolist()
    async with sessions.begin() as session:
        keywords = await keyword_candidates(session, request)
        assert [item.issue_id for item in keywords] == [1, 2]
        assert keywords[0].score > keywords[1].score
        semantic, strategy = await semantic_candidates(session, request, probe)
        assert [item.issue_id for item in semantic] == [1, 2]
        assert [item.score for item in semantic] == pytest.approx([1, 0.8])
        assert strategy == "exact"
        assert not await keyword_candidates(
            session, request.model_copy(update={"query": "+++"})
        )
        assert not await keyword_candidates(
            session, request.model_copy(update={"min_stars": 501})
        )
        indexes = (
            await session.scalars(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE tablename = 'github_issues'"
                )
            )
        ).all()
        assert any("USING hnsw" in definition for definition in indexes)
        assert any("USING gin" in definition for definition in indexes)

        monkeypatch.setattr(settings, "RETRIEVAL_HNSW_ENABLED", True)
        semantic, strategy = await semantic_candidates(session, request, probe)
        assert [item.issue_id for item in semantic] == [1, 2]
        assert strategy == "exact_fallback"

        await upsert_issues(
            session,
            [
                issue(1, "FastAPI revised").model_copy(
                    update={"labels": ["help wanted"]}
                )
            ],
        )
        keywords = await keyword_candidates(session, request)
        assert [item.issue_id for item in keywords] == [2]


@pytest.mark.asyncio
async def test_local_retrieval_updates_access_and_avoids_github(sessions, monkeypatch):
    async with sessions.begin() as session:
        await upsert_issues(session, [issue(1, "FastAPI")])
        await session.execute(
            update(GitHubIssue).values(
                last_accessed_at=datetime(2000, 1, 1, tzinfo=UTC)
            )
        )

    async def unexpected(*args, **kwargs):
        pytest.fail("Keyword local hit should use neither inference nor GitHub")

    monkeypatch.setattr(retrieval, "embed_query", unexpected)
    monkeypatch.setattr(retrieval, "search_issues", unexpected)
    response = await retrieval.retrieve_issues(
        RetrievalRequest(
            query="FastAPI",
            mode="keyword",
            limit=1,
            allow_github_discovery=True,
        )
    )
    assert [result.issue.id for result in response.results] == [1]
    assert response.source == "local" and response.diagnostics.local_sufficient
    assert not response.partial and not response.github_fallback_triggered
    async with sessions() as session:
        assert await session.scalar(
            select(
                GitHubIssue.last_accessed_at > func.now() - text("interval '1 minute'")
            )
        )


@pytest.mark.asyncio
async def test_discovery_persists_and_embeds_only_matching_rows_and_reuses_cache(
    sessions,
    monkeypatch,
):
    calls = []
    now = datetime.now(UTC).isoformat()

    def raw(issue_id, labels, assigned=False):
        return {
            "id": issue_id,
            "number": issue_id,
            "title": "FastAPI",
            "state": "open",
            "body": "",
            "repository_url": "https://api.github.com/repos/test/project",
            "labels": [{"name": label} for label in labels],
            "assignees": [{"id": 100}] if assigned else [],
            "html_url": "https://github.com/test/project/issues/1",
            "created_at": now,
            "updated_at": now,
        }

    class GitHub:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def search_issues(self, query, limit):
            calls.append((query, limit))
            return [
                raw(10, ["help wanted"]),
                raw(10, ["help wanted"]),
                raw(11, ["help wanted", "wontfix"]),
                raw(12, ["help wanted"], assigned=True),
                raw(13, ["help wanted"]),
            ]

        async def get_repository(self, owner, repo):
            return RepositoryData(
                id=1,
                full_name=f"{owner}/{repo}",
                language="Python",
                stars=200,
                html_url="https://github.com/test/project",
            )

    async def embed_query(query):
        return sample_vector("Compiler").tolist()

    def embed_issues(inputs):
        assert len(inputs) == 1
        return [sample_vector("Compiler")]

    monkeypatch.setattr(search, "GitHubClient", GitHub)
    monkeypatch.setattr(retrieval, "embed_query", embed_query)
    monkeypatch.setattr(
        embedding_pipeline.embedding_service, "embed_issues", embed_issues
    )
    monkeypatch.setattr(settings, "RETRIEVAL_DISCOVERY_EMBED_LIMIT", 1)

    request = RetrievalRequest(
        query="FastAPI",
        mode="semantic",
        limit=2,
        language="Python",
        required_labels=["help wanted"],
        excluded_labels=["wontfix"],
        min_stars=100,
        allow_github_discovery=True,
        discovery_keywords=["FastAPI"],
    )
    response = await retrieval.retrieve_issues(request)
    assert response.source == "github_discovery"
    assert response.github_fallback_triggered and not response.partial
    assert [row.issue.id for row in response.results] == [10]
    expected_query = (
        'is:issue is:open is:public no:assignee "FastAPI" language:"Python" '
        'label:"help wanted" -label:"wontfix"'
    )
    assert calls == [(expected_query, 100)]
    async with sessions() as session:
        assert (
            await session.scalars(select(GitHubIssue.id).order_by(GitHubIssue.id))
        ).all() == [10, 13]
        cached = await search.search_issues(
            retrieval.discovery_request(request), filters=request
        )
        assert cached.source == "cache" and len(calls) == 1
        assert [item.id for item in cached.issues] == [10, 13]


@pytest.mark.asyncio
async def test_agent_api_rechecks_constraints_against_postgres(sessions, monkeypatch):
    import httpx

    from app.api.routes import agent as agent_route
    from app.main import app
    from app.schemas.agent import (
        AgentDecision,
        AgentRequest,
        DeveloperPreferences,
        PreferenceExtraction,
    )
    from app.services.agent import runner, tools
    from app.services.agent.provider import ModelTurn, ToolCall

    class ScriptedModel:
        async def respond(self, _instructions, items, schema, _definitions):
            if schema is PreferenceExtraction:
                return ModelTurn(
                    text=PreferenceExtraction(
                        preferences=DeveloperPreferences.model_validate(
                            {
                                "hard_requirements": {
                                    "required_languages": ["Python", "Rust"],
                                    "excluded_languages": ["Rust"],
                                    "min_stars": 20,
                                }
                            }
                        ),
                        clarification_question=None,
                    ).model_dump_json()
                )
            if items[-1].get("type") != "function_call_output":
                arguments = '{"query":"fix","mode":"keyword","language":"Rust"}'
                return ModelTurn(
                    calls=[ToolCall("search_issues", arguments, "first")],
                    output=[
                        {
                            "type": "function_call",
                            "call_id": "first",
                            "name": "search_issues",
                            "arguments": arguments,
                        }
                    ],
                )
            if items[-1]["call_id"] == "first":
                assert '"candidates":[]' in items[-1]["output"]
                arguments = '{"query":"fix","mode":"keyword","min_stars":0}'
                return ModelTurn(
                    calls=[ToolCall("search_issues", arguments, "second")],
                    output=[
                        {
                            "type": "function_call",
                            "call_id": "second",
                            "name": "search_issues",
                            "arguments": arguments,
                        }
                    ],
                )
            # Simulate an issue becoming assigned between retrieval and the final answer.
            async with sessions.begin() as session:
                await session.execute(
                    update(GitHubIssue)
                    .where(GitHubIssue.id == 11)
                    .values(assigned=True)
                )
            return ModelTurn(
                text=AgentDecision(
                    status="results",
                    candidate_ids=[11, 10],
                    clarification_question=None,
                ).model_dump_json()
            )

    async def run_agent(request: AgentRequest):
        return await runner.run_agent(request, ScriptedModel())

    monkeypatch.setattr(agent_route, "run_agent", run_agent)
    monkeypatch.setattr(tools, "AsyncSessionLocal", sessions)
    monkeypatch.setattr(settings, "RETRIEVAL_GITHUB_ENABLED", False)
    async with sessions.begin() as session:
        await session.execute(
            update(Repository)
            .where(Repository.id == 1)
            .values(language="Python", stars=30)
        )
        session.add(
            Repository(
                id=2,
                full_name="test/rust",
                language="Rust",
                stars=50,
                html_url="https://github.com/test/rust",
            )
        )
        await session.flush()
        await upsert_issues(
            session,
            [
                issue(10, "fix one"),
                issue(11, "fix two"),
                issue(12, "fix three").model_copy(update={"repository_id": 2}),
            ],
        )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/agent/chat",
            json={
                "message": "Find fixes in Python or Rust repositories with at least 20 stars, but exclude Rust."
            },
        )
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "results"
    assert result["candidate_ids"] == [10]
    assert result["candidates"][0]["repository"] == "test/project"
    assert result["candidates"][0]["availability"] == "stored_open_unassigned"
