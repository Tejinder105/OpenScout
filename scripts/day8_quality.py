"""Fixed-corpus retrieval and recommendation quality measurements."""

import itertools
from datetime import UTC, datetime
from math import log2
from statistics import mean
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from app.config import settings
from app.database.retrieval import keyword_candidates
from app.schemas.memory import ProfilePreferences
from app.schemas.recommendation import AvailabilityVerification
from app.schemas.recommendation_request import RecommendationRequest
from app.schemas.retrieval import RetrievalRequest
from app.services import retrieval
from app.services.embeddings import embed_query
from app.services.memory.merge import agent_preferences
from app.services.recommendation import pipeline
from app.services.recommendation.scoring import eligible
from scripts.evaluate_recommendations import UNAVAILABLE, FixtureRanker, MeasuredRanker
from scripts.evaluate_retrieval import explain, meets_filters, vectors


def graded_metrics(ids, grades):
    """Use judged ranks and report separately how much of the returned list was judged."""
    labels = {int(issue): grade for issue, grade in grades.items()}
    judged = [labels[issue] for issue in ids if issue in labels]
    reference = sorted(labels.values(), reverse=True)
    relevant = sum(grade >= 2 for grade in reference)
    first = next((index for index, grade in enumerate(judged, 1) if grade >= 2), None)

    def dcg(values):
        return sum(
            (2**grade - 1) / log2(index + 2) for index, grade in enumerate(values[:10])
        )

    def precision(k):
        sample = judged[:k]
        return sum(grade >= 2 for grade in sample) / len(sample) if sample else None

    return {
        "precision_at_5_judged": precision(5),
        "precision_at_10_judged": precision(10),
        "recall_at_20_pool": sum(grade >= 2 for grade in judged[:20]) / relevant
        if relevant
        else None,
        "mrr_judged": 1 / first if first else 0 if relevant else None,
        "ndcg_at_10_judged": dcg(judged) / dcg(reference) if dcg(reference) else None,
        "judged_at_10": sum(issue in labels for issue in ids[:10])
        / max(1, len(ids[:10])),
        "unjudged_returned": sum(issue not in labels for issue in ids),
        "returned": len(ids),
        "empty": not ids,
    }


def latency(samples):
    values = sorted(samples)
    if not values:
        return None

    def at(fraction):
        rank = (len(values) - 1) * fraction
        lower = int(rank)
        return round(
            values[lower]
            + (values[min(lower + 1, len(values) - 1)] - values[lower])
            * (rank - lower),
            3,
        )

    return {
        "n": len(values),
        "mean_ms": round(mean(values), 3),
        "p50_ms": at(0.5),
        "p95_ms": at(0.95),
        "p99_ms": at(0.99) if len(values) >= 100 else None,
    }


def summarize_methods(cases):
    summary = {}
    for name in cases[0]["methods"]:
        results = [case["methods"][name] for case in cases]
        summary[name] = {
            key: round(mean(values), 4)
            for key, value in results[0].items()
            if (isinstance(value, (float, int)) or value is None)
            and key != "elapsed_ms"
            and (
                values := [
                    row[key]
                    for row in results
                    if isinstance(row.get(key), (float, int))
                ]
            )
        }
        summary[name]["latency"] = latency([row["elapsed_ms"] for row in results])
    return summary


async def retrieval_quality(sessions, schema, snapshot, cases):
    documents = {row["id"]: row for row in snapshot["issues"]}
    repositories = {row["id"]: row for row in snapshot["repositories"]}
    reports, embedding_ms, ann_rates = [], [], []
    probe = RetrievalRequest(query="FastAPI")
    probe_embedding = await embed_query(probe.query)
    plans = {
        "exact": await explain(
            sessions, schema, probe, probe_embedding, approximate=False
        ),
        "hnsw": await explain(
            sessions,
            schema,
            probe,
            probe_embedding,
            approximate=True,
            isolate_index=True,
        ),
    }
    async with sessions.begin() as db:
        from sqlalchemy import text

        from app.database.retrieval import keyword_statement

        await db.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
        conn = await db.connection()
        sql = keyword_statement(probe).compile(
            dialect=conn.dialect, compile_kwargs={"literal_binds": True}
        )
        for name in ("planner_default", "index_forced"):
            if name == "index_forced":
                await db.execute(text("SET LOCAL enable_seqscan = off"))
            plan = (
                await conn.exec_driver_sql(
                    f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}"
                )
            ).scalar_one()
            plans[f"fts_{name}"] = (
                plan if isinstance(plan, list) else __import__("json").loads(plan)
            )

    for item in cases:
        request = RetrievalRequest(query=item["query"], limit=20, **item["filters"])
        started = perf_counter()
        embedding = await embed_query(request.query)
        inference = (perf_counter() - started) * 1000
        embedding_ms.append(inference)
        started = perf_counter()
        async with sessions() as db:
            keyword = await keyword_candidates(db, request)
        sql_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        exact = await vectors(sessions, request, embedding)
        exact_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        hnsw = await vectors(sessions, request, embedding, approximate=True)
        hnsw_ms = (perf_counter() - started) * 1000
        started = perf_counter()
        hybrid = retrieval.reciprocal_rank_fusion(
            exact, keyword, settings.RETRIEVAL_RRF_K
        )
        combined_ms = (perf_counter() - started) * 1000 + sql_ms + exact_ms
        exact_neighbors = {row.issue_id for row in exact[:10]}
        if exact_neighbors:
            ann_rates.append(
                len(exact_neighbors & {row.issue_id for row in hnsw[:10]})
                / len(exact_neighbors)
            )
        methods = {}
        for name, rows, measured, mode in (
            ("postgres_fts", keyword, sql_ms, "keyword"),
            ("exact_semantic", exact, exact_ms + inference, "semantic"),
            ("hnsw_semantic", hnsw, hnsw_ms + inference, "semantic"),
            ("hybrid_rrf", hybrid, combined_ms + inference, "hybrid"),
        ):
            ids = [row.issue_id for row in rows[:20]]
            now = datetime.now(UTC)
            coverage, _ = retrieval.local_coverage(
                request.model_copy(update={"mode": mode}),
                [
                    (
                        now,
                        row.semantic_similarity
                        if name == "hybrid_rrf"
                        else row.score
                        if name != "postgres_fts"
                        else None,
                    )
                    for row in rows[:20]
                ],
            )
            methods[name] = {
                **graded_metrics(ids, item["grades"]),
                "ids": ids,
                "eligibility_violations": sum(
                    not meets_filters(
                        documents[issue],
                        repositories[documents[issue]["repository_id"]],
                        request,
                    )
                    for issue in ids
                ),
                "elapsed_ms": round(measured, 3),
                "would_try_discovery": not coverage
                and retrieval.discovery_request(request) is not None,
            }
        reports.append({"case": item["id"], "methods": methods})
    return {
        "cases": reports,
        "summary": summarize_methods(reports),
        "warm_embedding": latency(embedding_ms),
        "ann_recall_at_10": round(mean(ann_rates), 4) if ann_rates else None,
        "ann_query_count": len(ann_rates),
        "plans": plans,
        "github_keyword_comparison": {
            "status": "not_measured",
            "reason": "Fixed fixture IDs have no captured GitHub ranking.",
        },
    }


def recommendation_metrics(ids, case, rows, hard, elapsed):
    return {
        **graded_metrics(ids, case["grades"]),
        "ids": ids,
        "learning_hit_at_3": any(
            value in case["learning_matches"] for value in ids[:3]
        ),
        "preferred_at_3": sum(value in case["preferred_matches"] for value in ids[:3])
        / 3,
        "beginner_label_fraction": (
            sum("good first issue" in rows[value].issue.labels for value in ids)
            / len(ids)
            if ids
            else None
        ),
        "repository_diversity": len({rows[value].repository.id for value in ids}),
        "eligibility_violations": sum(not eligible(rows[value], hard) for value in ids),
        "elapsed_ms": round(elapsed, 3),
    }


async def recommendation_quality(cases, client=None):
    results = []
    for case in cases:
        base = ProfilePreferences.model_validate(case["profile"])
        developer = agent_preferences(base)
        hard = developer.hard_requirements
        request = pipeline.retrieval_request(case["query"], developer, False)
        baseline = pipeline.retrieval_request(
            case["query"],
            developer.model_copy(
                update={
                    "technical_skills": [],
                    "programming_languages": [],
                    "frameworks_and_tools": [],
                    "areas_of_interest": [],
                    "desired_contribution_skills": [],
                    "preferred_contribution_types": [],
                }
            ),
            False,
        )
        methods, candidates = {}, {}
        for name, variant in (
            ("keyword", baseline.model_copy(update={"mode": "keyword"})),
            ("semantic", baseline.model_copy(update={"mode": "semantic"})),
            ("hybrid", baseline),
            ("hybrid_with_profile", request),
        ):
            started = perf_counter()
            response = await retrieval.retrieve_issues(variant)
            for row in response.results:
                candidates[row.issue.id] = row
            ids = [
                row.issue.id
                for row in response.results
                if row.issue.id not in UNAVAILABLE and eligible(row, hard)
            ][:10]
            methods[name] = recommendation_metrics(
                ids, case, candidates, hard, (perf_counter() - started) * 1000
            )
        checks = []

        async def simulated(_github, row, target=candidates, attempts=checks):
            status = UNAVAILABLE.get(row.issue.id, "verified_open_unassigned")
            attempts.append(status)
            target[row.issue.id] = row
            return AvailabilityVerification(
                status=status, checked_at=datetime.now(UTC), source="github"
            ), row

        measured = MeasuredRanker(client or FixtureRanker())
        with patch.object(pipeline, "verify_candidate", simulated):
            response = await pipeline.recommend(
                uuid4(),
                RecommendationRequest(
                    query=case["query"], limit=10, allow_github_discovery=False
                ),
                profile=base,
                model=measured,
            )
        ids = [item.issue_id for item in response.recommendations]
        explanations = [item for item in response.recommendations if item.explanation]
        grounded = 0
        invented_skills = 0
        known = {
            item.casefold()
            for item in base.skills + base.programming_languages + base.frameworks
        }
        for item in explanations:
            issue = candidates[item.issue_id].issue
            grounded += all(
                ref.excerpt
                in (
                    issue.labels
                    if ref.source == "label"
                    else getattr(issue, ref.source)
                )
                for ref in item.explanation.evidence
            )
            invented_skills += sum(
                skill.casefold() not in known for skill in item.matching_skills
            )
        methods["personalized"] = {
            **recommendation_metrics(
                ids, case, candidates, hard, response.processing_ms
            ),
            "returned_method": response.ranking_method,
            "partial": response.partial,
            "explanations": len(explanations),
            "grounded_explanations": grounded,
            "invented_existing_skills": invented_skills,
            "verified_rate": checks.count("verified_open_unassigned") / len(checks)
            if checks
            else None,
            "checks": len(checks),
            "model_calls": measured.calls,
            **measured.tokens,
            "scores": {
                str(item.issue_id): item.scores.model_dump()
                for item in response.recommendations
                if item.scores
            },
        }
        results.append({"case": case["id"], "methods": methods})
    pairs = []
    for left, right in itertools.pairwise(cases):
        if left["query"] == right["query"]:
            a, b = (
                next(row for row in results if row["case"] == item["id"])
                for item in (left, right)
            )
            pairs.append(
                {
                    "cases": [left["id"], right["id"]],
                    "personalized_ranks_differ": a["methods"]["personalized"]["ids"]
                    != b["methods"]["personalized"]["ids"],
                }
            )
    return {
        "cases": results,
        "summary": summarize_methods(results),
        "same_query_pairs": pairs,
    }
