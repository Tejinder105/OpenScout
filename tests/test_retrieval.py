import asyncio

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

from app.config import settings
from app.database.retrieval import Candidate, keyword_statement
from app.main import app
from app.schemas.retrieval import RetrievalDiagnostics, RetrievalRequest
from app.schemas.search import SearchResponse
from app.services import embeddings, retrieval
from app.services.github import GitHubRateLimitError
from app.services.search import discovery_query


def test_rrf_deduplicates_preserves_scores_and_breaks_ties():
    ranked = retrieval.reciprocal_rank_fusion(
        [Candidate(4, 0.9), Candidate(2, 0.8), Candidate(4, 0.2)],
        [Candidate(2, 5), Candidate(4, 4), Candidate(1, 1)],
        60,
    )
    assert [item.issue_id for item in ranked] == [2, 4, 1]
    assert ranked[0].combined_score == pytest.approx(1 / 61 + 1 / 62)
    assert ranked[1].semantic_similarity == 0.9
    assert ranked[0].keyword_rank == 5
    assert ranked[2].combined_score == pytest.approx(1 / 63)


@pytest.mark.asyncio
async def test_query_embedding_offloads_and_validates(monkeypatch):
    import threading

    event_loop_thread = threading.get_ident()

    def model(query):
        assert query == "FastAPI error"
        assert threading.get_ident() != event_loop_thread
        return np.ones(384, dtype=np.float32)

    monkeypatch.setattr(embeddings.embedding_service, "embed_text", model)
    vector = await embeddings.embed_query(" FastAPI   error ")
    assert len(vector) == 384 and np.linalg.norm(vector) == pytest.approx(1)
    monkeypatch.setattr(
        embeddings.embedding_service, "embed_text", lambda _: np.zeros(384)
    )
    with pytest.raises(embeddings.EmbeddingError):
        await embeddings.embed_query("FastAPI")


def test_database_search_values_are_bound_and_discovery_words_are_quoted():
    request = RetrievalRequest(
        query='find "is:closed" SQLAlchemy',
        repository="owner/repo",
        language="C++",
        required_labels=["label'"],
        discovery_keywords=["SQLAlchemy"],
    )
    stmt = keyword_statement(request).compile(dialect=postgresql.dialect())
    assert request.query in stmt.params.values()
    assert request.query not in str(stmt)
    query = discovery_query(retrieval.discovery_request(request), request)
    assert (
        query
        == 'is:issue is:open is:public no:assignee "SQLAlchemy" repo:owner/repo language:"C++" '
        'label:"label\'"'
    )
    derived = retrieval.discovery_request(
        request.model_copy(update={"discovery_keywords": []})
    )
    assert '"is:closed"' not in derived.build_query()
    assert (
        len(
            retrieval.discovery_request(
                RetrievalRequest(
                    query="test",
                    discovery_keywords=["a" * 40] * 5,
                )
            ).keywords
        )
        <= 200
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"query": " "},
        {"query": "bad\u0000text"},
        {"query": "test", "limit": 51},
        {"query": "test", "mode": "unknown"},
        {"query": "test", "min_stars": -1},
        {"query": "test", "repository": "not/repository/name"},
        {"query": "test", "discovery_keywords": ["is:closed"]},
        {"query": "test", "required_labels": ["   "]},
    ],
)
def test_api_validates_retrieval_request(payload):
    response = TestClient(app).post("/api/search/retrieve", json=payload)
    assert response.status_code == 422
    assert "/api/search/issues" in app.openapi()["paths"]
    assert "/api/search/retrieve" in app.openapi()["paths"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("behavior", "partial_reason"),
    [
        ("empty", None),
        ("rate_limited", "github_rate_limited"),
        ("timeout", "search_timeout"),
    ],
)
async def test_fallback_uses_one_bounded_discovery_and_reports_partial(
    monkeypatch, behavior, partial_reason
):
    calls = []

    async def empty_local(*args):
        return retrieval.LocalResults(
            [],
            RetrievalDiagnostics(
                local_sufficient=False,
                semantic_candidates=0,
                keyword_candidates=0,
                fresh_candidates=0,
                vector_strategy="none",
            ),
        )

    async def discover(search, *, filters):
        calls.append(search)
        assert filters.language == "Python"
        if behavior == "rate_limited":
            raise GitHubRateLimitError
        if behavior == "timeout":
            await asyncio.sleep(10)
        return SearchResponse(
            query=search.build_query(), count=0, source="github", issues=[]
        )

    monkeypatch.setattr(retrieval, "local_retrieval", empty_local)
    monkeypatch.setattr(retrieval, "search_issues", discover)
    monkeypatch.setattr(settings, "RETRIEVAL_TIMEOUT_SECONDS", 0.12)
    request = RetrievalRequest(
        query="FastAPI",
        language="Python",
        mode="keyword",
        allow_github_discovery=True,
    )
    response = await retrieval.retrieve_issues(request)
    assert len(calls) == 1 and calls[0].limit == 100
    assert response.source == "local" and response.github_fallback_triggered
    assert response.count == 0
    assert response.partial == bool(partial_reason)
    assert response.diagnostics.partial_reason == partial_reason
