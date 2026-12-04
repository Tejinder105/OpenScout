import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api.routes import auth
from app.api.routes import memory as memory_route
from app.config import settings
from app.database.connection import Base
from app.database.embeddings import valid_embedding
from app.database.models import GitHubIssue
from app.database.repository import upsert_issues, upsert_repository
from app.main import app
from app.schemas.issue import IssueData, RepositoryData
from app.schemas.retrieval import RetrievedIssue
from app.services import retrieval
from app.services.agent.provider import ModelTurn
from app.services.github import IssueSnapshot
from app.services.recommendation import pipeline, verification
from app.utils.hashing import generate_content_hash

pytestmark = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL with pgvector"
)


@pytest.mark.asyncio
async def test_verification_upsert_preserves_or_invalidates_embedding(monkeypatch):
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    name = f"day7_test_{uuid4().hex}"
    scoped = engine.execution_options(schema_translate_map={None: name})
    sessions = async_sessionmaker(scoped, expire_on_commit=False)
    monkeypatch.setattr(verification, "AsyncSessionLocal", sessions)
    now = datetime.now(UTC)
    issue = IssueData(
        id=1,
        repository_id=1,
        number=1,
        title="Test integration",
        body="original",
        state="open",
        labels=["documentation"],
        assigned=False,
        comments=0,
        html_url="https://github.com/example/project/issues/1",
        created_at=now,
        updated_at=now,
    )
    try:
        async with scoped.begin() as db:
            await db.execute(CreateSchema(name))
            await db.run_sync(Base.metadata.create_all)
        async with sessions.begin() as db:
            await upsert_repository(
                db,
                RepositoryData(
                    id=1,
                    full_name="example/project",
                    language="Python",
                    html_url="https://github.com/example/project",
                ),
            )
            await upsert_issues(db, [issue])
            await db.execute(
                update(GitHubIssue).values(
                    embedding=[1.0] + [0.0] * 383,
                    embedding_model=settings.embedding_model_identity,
                    embedding_content_hash=generate_content_hash(
                        issue.title, issue.body
                    ),
                    embedded_at=now,
                )
            )
        async with sessions() as db:
            stored_issue, repo = await verification.read_candidate(db, issue.id)
            candidate = RetrievedIssue.model_validate(
                {
                    "issue": stored_issue,
                    "repository": {
                        **RepositoryData.model_validate(
                            repo, from_attributes=True
                        ).model_dump(),
                        "synced_at": repo.synced_at,
                        "last_synced_at": repo.last_synced_at,
                    },
                    "synced_at": stored_issue.synced_at,
                }
            )

        def github(remote):
            async def snapshot(*args, **kwargs):
                return IssueSnapshot(remote, None)

            return SimpleNamespace(get_issue_snapshot=snapshot)

        count_updated = issue.model_copy(
            update={"comments": 2, "updated_at": now + timedelta(seconds=1)}
        )
        result, latest = await verification.verify_candidate(
            github(count_updated), candidate
        )
        assert result.status == "verified_open_unassigned"
        async with sessions.begin() as db:
            assert (
                await db.scalar(
                    select(GitHubIssue.id).where(
                        valid_embedding(settings.embedding_model_identity)
                    )
                )
                == issue.id
            )
            # Simulate a subsequent sync. Its upsert invalidates the verification snapshot.
            await upsert_issues(db, [count_updated])
            row = await db.get(GitHubIssue, issue.id)
            assert row.verification is None

        edited = count_updated.model_copy(
            update={"body": "changed scope", "updated_at": now + timedelta(seconds=2)}
        )
        result, latest = await verification.verify_candidate(github(edited), latest)
        assert result.source == "github"
        assert latest.issue.body == "changed scope"
        assert verification.issue_hash(latest.issue) != verification.issue_hash(
            candidate.issue
        )
        async with sessions() as db:
            assert (
                await db.scalar(
                    select(GitHubIssue.id).where(
                        valid_embedding(settings.embedding_model_identity)
                    )
                )
                is None
            )
        for module in (auth, memory_route, retrieval, pipeline):
            monkeypatch.setattr(module, "AsyncSessionLocal", sessions)

        async def embedding(_query):
            return [1.0] + [0.0] * 383

        class FixtureModel:
            def __init__(self, *_args, **_kwargs):
                pass

            @staticmethod
            @asynccontextmanager
            async def connect(**_kwargs):
                yield None

            async def respond(self, *args):
                return ModelTurn(
                    text=(
                        '{"evaluations":[{"issue_id":1,"scores":{"skill_compatibility":null,'
                        '"interest_alignment":80,"learning_value":null,"difficulty_suitability":null},'
                        '"estimated_difficulty":"unknown","matching_skills":[],"potential_missing_skills":[],'
                        '"match_reasons":["intent"],"learning_opportunities":[],"evidence":'
                        '[{"source":"title","excerpt":"Test integration"}],"uncertainties":[],'
                        '"potential_hard_constraint_conflicts":[]}]}'
                    ),
                )

        monkeypatch.setattr(retrieval, "embed_query", embedding)
        monkeypatch.setattr(pipeline, "OpenRouterClient", FixtureModel)
        monkeypatch.setattr(settings, "OPENROUTER_API_KEY", SecretStr("fixture"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            account = await client.post("/api/auth/sessions", json={})
            headers = {"Authorization": f"Bearer {account.json()['access_token']}"}
            payload = {
                "query": "Integration testing",
                "limit": 1,
                "allow_github_discovery": False,
            }
            recommendation = await client.post(
                "/api/recommendations", json=payload, headers=headers
            )
            assert recommendation.status_code == 200
            result = recommendation.json()
            assert result["ranking_method"] == "personalized_llm"
            assert result["recommendations"][0]["availability"]["source"] == "cache"
            saved = await client.get("/api/profile", headers=headers)
            changed = await client.patch(
                "/api/profile",
                headers=headers,
                json={
                    "profile_version": saved.json()["profile_version"],
                    "updates": [
                        {
                            "field": "excluded_languages",
                            "operation": "ADD",
                            "value": ["Python"],
                        }
                    ],
                },
            )
            assert changed.status_code == 200
            excluded = await client.post(
                "/api/recommendations", json=payload, headers=headers
            )
            assert excluded.json()["recommendations"] == []
    finally:
        async with engine.begin() as db:
            await db.execute(DropSchema(name, if_exists=True, cascade=True))
        await engine.dispose()
