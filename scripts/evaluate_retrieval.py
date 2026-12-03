import asyncio
import json
from datetime import UTC, datetime
from math import log2
from pathlib import Path
from statistics import mean, median, quantiles
from time import perf_counter
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.config import settings
from app.database.connection import Base
from app.database.repository import upsert_issues, upsert_repository
from app.database.retrieval import (
    Candidate,
    configure_hnsw,
    keyword_candidates,
    vector_statement,
)
from app.schemas.issue import IssueData, RepositoryData
from app.schemas.retrieval import RetrievalRequest
from app.services import embedding_pipeline
from app.services.embeddings import embed_query
from app.services.retrieval import (
    discovery_request,
    local_coverage,
    reciprocal_rank_fusion,
)

FIXTURE = Path(__file__).resolve().parents[1] / "evaluations" / "retrieval_fixture.json"


def relevance_metrics(ids: list[int], relevant: set[int]) -> dict:
    hits = [index for index, issue_id in enumerate(ids, 1) if issue_id in relevant]
    return {
        "precision@10": sum(rank <= 10 for rank in hits) / 10,
        "recall@20": sum(rank <= 20 for rank in hits) / len(relevant)
        if relevant
        else None,
        "mrr": 1 / hits[0] if hits else 0,
        "ndcg@10": (
            sum(1 / log2(rank + 1) for rank in hits if rank <= 10)
            / sum(1 / log2(rank + 1) for rank in range(1, min(10, len(relevant)) + 1))
            if relevant
            else 0
        ),
    }


def meets_filters(issue: dict, repo: dict, request: RetrievalRequest) -> bool:
    labels = set(issue["labels"])
    return (
        issue.get("state", "open") == "open"
        and not issue.get("assigned", False)
        and (
            not request.language or repo["language"].lower() == request.language.lower()
        )
        and (
            not request.repository
            or repo["full_name"].lower() == request.repository.lower()
        )
        and (request.min_stars is None or repo["stars"] >= request.min_stars)
        and labels.issuperset(request.required_labels)
        and labels.isdisjoint(request.excluded_labels)
    )


async def vectors(sessions, request, embedding, *, approximate=False):
    async with sessions.begin() as session:
        if approximate:
            await configure_hnsw(session)
            # Isolate ANN for recall measurement even when the planner prefers an exact scan.
            await session.execute(text("SET LOCAL enable_seqscan = off"))
            await session.execute(text("SET LOCAL enable_sort = off"))
        rows = await session.execute(
            vector_statement(request, embedding, approximate=approximate)
        )
        return [Candidate(issue_id, 1 - distance) for issue_id, distance in rows]


async def explain(
    sessions, schema, request, embedding, *, approximate, isolate_index=False
):
    async with sessions.begin() as session:
        await session.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
        if approximate:
            await configure_hnsw(session)
        if isolate_index:
            await session.execute(text("SET LOCAL enable_seqscan = off"))
            await session.execute(text("SET LOCAL enable_sort = off"))
        connection = await session.connection()
        stmt = vector_statement(request, embedding, approximate=approximate)
        sql = stmt.compile(
            dialect=connection.dialect, compile_kwargs={"literal_binds": True}
        )
        result = (
            await connection.exec_driver_sql(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}"
            )
        ).scalar_one()
        plan = (json.loads(result) if isinstance(result, str) else result)[0]

    def indexes(node):
        names = [node["Index Name"]] if "Index Name" in node else []
        return names + [
            name for child in node.get("Plans", []) for name in indexes(child)
        ]

    return {
        "indexes": indexes(plan["Plan"]),
        "execution_ms": plan["Execution Time"],
        "planning_ms": plan["Planning Time"],
    }


async def evaluate(sessions, schema, data, now):
    documents = {issue["id"]: issue for issue in data["issues"]}
    repos = {repo["id"]: repo for repo in data["repositories"]}
    methods = {name: [] for name in ("keyword", "exact", "hnsw", "hybrid")}
    ann_recall = []
    inference_times = []
    probe = RetrievalRequest(query="pgvector")
    probe_embedding = await embed_query(probe.query)
    plans = {
        "exact": await explain(
            sessions, schema, probe, probe_embedding, approximate=False
        ),
        "hnsw_planner_default": await explain(
            sessions, schema, probe, probe_embedding, approximate=True
        ),
        "hnsw_isolated": await explain(
            sessions,
            schema,
            probe,
            probe_embedding,
            approximate=True,
            isolate_index=True,
        ),
    }
    if "ix_github_issues_embedding_hnsw" not in plans["hnsw_isolated"]["indexes"]:
        raise RuntimeError(f"Evaluation did not exercise the HNSW index: {plans}")

    for item in data["queries"]:
        request = RetrievalRequest(query=item["query"], limit=20, **item["filters"])
        relevant = set(item["relevant"])
        if not all(
            meets_filters(
                documents[item_id], repos[documents[item_id]["repository_id"]], request
            )
            for item_id in relevant
        ):
            raise ValueError(f"Fixture label violates hard filters for {request.query}")
        started = perf_counter()
        embedding = await embed_query(request.query)
        inference_ms = (perf_counter() - started) * 1000
        inference_times.append(inference_ms)
        started = perf_counter()
        async with sessions() as session:
            keyword = await keyword_candidates(session, request)
        keyword_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        exact = await vectors(sessions, request, embedding)
        exact_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        approximate = await vectors(sessions, request, embedding, approximate=True)
        hnsw_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        hybrid = reciprocal_rank_fusion(exact, keyword, settings.RETRIEVAL_RRF_K)
        rrf_ms = (perf_counter() - started) * 1000

        exact_top = {row.issue_id for row in exact[:10]}
        if exact_top:
            ann_recall.append(
                len(exact_top & {row.issue_id for row in approximate[:10]})
                / len(exact_top)
            )

        for method, mode, candidates, scores, latency in (
            ("keyword", "keyword", keyword, {}, keyword_ms),
            (
                "exact",
                "semantic",
                exact,
                {row.issue_id: row.score for row in exact},
                exact_ms + inference_ms,
            ),
            (
                "hnsw",
                "semantic",
                approximate,
                {row.issue_id: row.score for row in approximate},
                hnsw_ms + inference_ms,
            ),
            (
                "hybrid",
                "hybrid",
                hybrid,
                {row.issue_id: row.semantic_similarity for row in hybrid},
                exact_ms + keyword_ms + rrf_ms + inference_ms,
            ),
        ):
            ids = [row.issue_id for row in candidates[:20]]
            variant = request.model_copy(update={"mode": mode})
            sufficient, _ = local_coverage(
                variant, [(now, scores.get(issue_id)) for issue_id in ids]
            )
            methods[method].append(
                {
                    **relevance_metrics(ids, relevant),
                    "latency_ms": latency,
                    "local_success": sufficient,
                    "fallback_triggered": not sufficient
                    and discovery_request(variant) is not None,
                    "hard_filter_violations": sum(
                        not meets_filters(
                            documents[issue_id],
                            repos[documents[issue_id]["repository_id"]],
                            variant,
                        )
                        for issue_id in ids
                    ),
                }
            )

    summary = {}
    for method, rows in methods.items():
        summary[method] = {
            key: round(mean(row[key] for row in rows if row[key] is not None), 4)
            for key in (
                "precision@10",
                "recall@20",
                "mrr",
                "ndcg@10",
                "local_success",
                "fallback_triggered",
            )
        }
        latencies = [row["latency_ms"] for row in rows]
        summary[method].update(
            median_ms=round(median(latencies), 2),
            p95_ms=round(quantiles(latencies, n=100)[94], 2),
            hard_filter_violations=sum(row["hard_filter_violations"] for row in rows),
        )
    return {
        "queries": len(data["queries"]),
        "issues": len(documents),
        "warm_query_embedding_median_ms": round(median(inference_times), 2),
        "hnsw_exact_neighbor_recall@10": round(mean(ann_recall), 4),
        "queries_with_exact_neighbors": len(ann_recall),
        "methods": summary,
        "plans": plans,
    }


async def main():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    schema = f"retrieval_eval_{uuid4().hex}"
    engine = create_async_engine(settings.DATABASE_URL)
    scoped = engine.execution_options(schema_translate_map={None: schema})
    sessions = async_sessionmaker(scoped, expire_on_commit=False)
    previous_sessions = embedding_pipeline.AsyncSessionLocal
    now = datetime.now(UTC)
    try:
        async with scoped.begin() as connection:
            await connection.execute(CreateSchema(schema))
            await connection.run_sync(Base.metadata.create_all)
        async with sessions.begin() as session:
            version = await session.scalar(
                text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
            )
            for repo in data["repositories"]:
                await upsert_repository(
                    session, RepositoryData(**repo, html_url="https://example.org")
                )
            await upsert_issues(
                session,
                [
                    IssueData(
                        **{"state": "open", "assigned": False, **issue},
                        number=issue["id"],
                        comments=0,
                        html_url="https://example.org",
                        created_at=now,
                        updated_at=now,
                    )
                    for issue in data["issues"]
                ],
            )
        embedding_pipeline.AsyncSessionLocal = sessions
        metrics = await embedding_pipeline.process_embeddings(batch_size=32)
        if metrics.failed or metrics.stored != metrics.selected:
            raise RuntimeError("Fixture embedding failed")
        report = await evaluate(sessions, schema, data, now)
        print(
            json.dumps(
                {"pgvector": version, "embedded": metrics.stored, **report}, indent=2
            )
        )
    finally:
        embedding_pipeline.AsyncSessionLocal = previous_sessions
        async with engine.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
