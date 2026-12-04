import argparse
import asyncio
import json
import os
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.config import settings
from app.database.connection import Base
from app.database.repository import upsert_issues, upsert_repository
from app.schemas.issue import IssueData, RepositoryData
from app.schemas.memory import ProfilePreferences
from app.schemas.recommendation import AvailabilityVerification, EvaluationBatch
from app.schemas.recommendation_request import RecommendationRequest
from app.services import embedding_pipeline, retrieval
from app.services.agent.provider import ModelTurn, OpenRouterClient
from app.services.embeddings import EmbeddingError
from app.services.memory.merge import agent_preferences
from app.services.recommendation import pipeline
from app.services.recommendation.scoring import contains_term, eligible
from scripts.evaluate_retrieval import FIXTURE, relevance_metrics

PROFILES = (
    Path(__file__).resolve().parents[1] / "evaluations" / "recommendation_profiles.json"
)
# Simulate an assignment and an issue that disappeared after ingestion.
UNAVAILABLE = {3: "assigned", 14: "not_found_or_inaccessible"}


class FixtureRanker:
    """Exercise the real validation and scoring flow without using a provider."""

    async def respond(self, instructions, items, schema, tools):
        assert schema is EvaluationBatch
        data = json.loads(items[0]["content"])
        profile = data["effective_profile"]
        rows = []
        for item in data["candidate_issues"]:
            sources = [
                ("title", item["title"]),
                ("body", item["body"][:120]),
                *(("label", label) for label in item["labels"]),
            ]
            matched = {}
            evidence = []
            for field in (
                "technical_skills",
                "areas_of_interest",
                "desired_contribution_skills",
            ):
                matched[field] = []
                for value in profile.get(field, []):
                    reference = next(
                        (
                            (source, text)
                            for source, text in sources
                            if contains_term(text, value)
                        ),
                        None,
                    )
                    if reference and (len(evidence) < 3 or reference in evidence):
                        matched[field].append(value)
                        if reference not in evidence:
                            evidence.append(reference)
            skills, interests, goals = matched.values()
            reasons = [
                name
                for name, values in (
                    ("skills", skills),
                    ("interests", interests),
                    ("learning", goals),
                )
                if values
            ]
            beginner = ("label", "good first issue")
            difficulty = "unknown"
            if beginner in sources and (len(evidence) < 3 or beginner in evidence):
                if beginner not in evidence:
                    evidence.append(beginner)
                difficulty = "beginner"
                reasons.append("difficulty")
            rows.append(
                {
                    "issue_id": item["id"],
                    "scores": {
                        "skill_compatibility": 90 if skills else None,
                        "interest_alignment": 85 if interests else None,
                        "learning_value": 90 if goals else None,
                        "difficulty_suitability": 85
                        if difficulty == profile.get("preferred_difficulty")
                        else None,
                    },
                    "estimated_difficulty": difficulty,
                    "matching_skills": skills[:3],
                    "potential_missing_skills": [],
                    "match_reasons": reasons,
                    "learning_opportunities": goals[:3],
                    "evidence": [
                        {"source": source, "excerpt": text}
                        for source, text in (evidence or sources[:1])
                    ],
                    "uncertainties": [],
                    "potential_hard_constraint_conflicts": [],
                }
            )
        return ModelTurn(text=json.dumps({"evaluations": rows}))


class MeasuredRanker:
    def __init__(self, client):
        self.client = client
        self.calls = 0
        self.tokens = {"input_tokens": None, "output_tokens": None}

    async def respond(self, *args):
        self.calls += 1
        turn = await self.client.respond(*args)
        for name in self.tokens:
            count = getattr(turn, name)
            if count is not None:
                self.tokens[name] = (self.tokens[name] or 0) + count
        return turn


async def seed(sessions, now):
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    async with sessions.begin() as session:
        for row in data["repositories"]:
            await upsert_repository(
                session,
                RepositoryData(
                    **row,
                    html_url=f"https://github.com/{row['full_name']}",
                    archived=False,
                    private=False,
                    has_issues=True,
                    pushed_at=now,
                ),
            )
        await upsert_issues(
            session,
            [
                IssueData(
                    **{"state": "open", "assigned": False, **row},
                    number=row["id"],
                    comments=0,
                    html_url=f"https://github.com/fixture/repository/issues/{row['id']}",
                    created_at=now,
                    updated_at=now,
                )
                for row in data["issues"]
            ],
        )
    return len(data["issues"])


def quality(case, ids, rows, hard, stats, duration):
    return {
        **relevance_metrics(ids, set(case["relevant"])),
        "preferred_match_at_3": sum(
            issue_id in case["preferred_matches"] for issue_id in ids[:3]
        )
        / 3,
        "learning_goal_hit_at_3": float(
            any(issue_id in case["learning_matches"] for issue_id in ids[:3])
        ),
        "hard_constraint_violations": sum(not eligible(row, hard) for row in rows),
        "verified_rate": stats["passed"] / stats["checked"]
        if stats["checked"]
        else None,
        "elapsed_ms": round(duration, 2),
        "top_10": ids,
    }


async def evaluate_case(case, client, now):
    profile = ProfilePreferences.model_validate(case["profile"])
    developer = agent_preferences(profile)
    query = case["query"]
    request = pipeline.retrieval_request(query, developer, False)
    hard = developer.hard_requirements
    methods = {}
    stats = {"checked": 0, "passed": 0}

    async def verify(_github, row):
        status = UNAVAILABLE.get(row.issue.id, "verified_open_unassigned")
        stats["checked"] += 1
        stats["passed"] += status == "verified_open_unassigned"
        return AvailabilityVerification(
            status=status, checked_at=now, source="github"
        ), row

    for mode in ("keyword", "semantic", "hybrid"):
        stats.update(checked=0, passed=0)
        start = perf_counter()
        try:
            retrieved = await retrieval.retrieve_issues(
                request.model_copy(update={"mode": mode})
            )
        except EmbeddingError:
            methods[mode] = {"unavailable": "embedding model could not load"}
            continue
        rows = []
        for row in retrieved.results[: settings.VERIFICATION_MAX_CANDIDATES]:
            status, _ = await verify(None, row)
            if status.status == "verified_open_unassigned":
                rows.append(row)
            if len(rows) == 10:
                break
        methods[mode] = quality(
            case,
            [row.issue.id for row in rows],
            rows,
            hard,
            stats,
            (perf_counter() - start) * 1000,
        )
        if retrieved.diagnostics.partial_reason:
            methods[mode]["retrieval_limitation"] = retrieved.diagnostics.partial_reason

    stats.update(checked=0, passed=0)
    measured = MeasuredRanker(client)
    with patch.object(pipeline, "verify_candidate", verify):
        response = await pipeline.recommend(
            uuid4(),
            RecommendationRequest(query=query, allow_github_discovery=False, limit=10),
            profile=profile,
            model=measured,
        )
    candidates = {row.issue.id: row for row in retrieved.results}
    ids = [row.issue_id for row in response.recommendations]
    explained = [row for row in response.recommendations if row.explanation]
    supported = sum(
        all(
            cite.excerpt
            in (
                getattr(candidates[row.issue_id].issue, cite.source)
                if cite.source != "label"
                else candidates[row.issue_id].issue.labels
            )
            for cite in row.explanation.evidence
        )
        for row in explained
    )
    methods["personalized"] = {
        **quality(
            case,
            ids,
            [candidates[issue_id] for issue_id in ids],
            hard,
            stats,
            response.processing_ms,
        ),
        "returned_method": response.ranking_method,
        "grounded_explanations": supported,
        "explanations": len(explained),
        "model_calls": measured.calls,
        **measured.tokens,
    }
    return {"profile": case["name"], "methods": methods}


async def main(live_reranker):
    url = os.environ["TEST_DATABASE_URL"]
    schema = f"recommendation_eval_{uuid4().hex}"
    engine = create_async_engine(url)
    scoped = engine.execution_options(schema_translate_map={None: schema})
    sessions = async_sessionmaker(scoped, expire_on_commit=False)
    now = datetime.now(UTC)
    try:
        async with scoped.begin() as db:
            await db.execute(CreateSchema(schema))
            await db.run_sync(Base.metadata.create_all)
        issue_count = await seed(sessions, now)
        async with AsyncExitStack() as stack:
            for service in (embedding_pipeline, retrieval, pipeline):
                stack.enter_context(
                    patch.object(service, "AsyncSessionLocal", sessions)
                )
            embedding = await embedding_pipeline.process_embeddings(batch_size=32)
            if live_reranker:
                sdk = await stack.enter_async_context(
                    OpenRouterClient.connect(max_retries=0)
                )
                client = OpenRouterClient(
                    sdk,
                    model=settings.RERANK_MODEL,
                    max_output_tokens=settings.RERANK_MAX_OUTPUT_TOKENS,
                )
            else:
                client = FixtureRanker()
            cases = [
                await evaluate_case(case, client, now)
                for case in json.loads(PROFILES.read_text(encoding="utf-8"))
            ]
        averages = {}
        for name in ("keyword", "semantic", "hybrid", "personalized"):
            rows = [
                case["methods"][name]
                for case in cases
                if "unavailable" not in case["methods"][name]
            ]
            averages[name] = {
                metric: round(mean(values), 4)
                for metric in (
                    "precision@10",
                    "ndcg@10",
                    "preferred_match_at_3",
                    "learning_goal_hit_at_3",
                    "hard_constraint_violations",
                    "verified_rate",
                    "elapsed_ms",
                )
                if (
                    values := [
                        row[metric] for row in rows if row.get(metric) is not None
                    ]
                )
            }
        print(
            json.dumps(
                {
                    "issues": issue_count,
                    "embedded": embedding.stored,
                    "embedding_failures": embedding.failed,
                    "reranker": settings.RERANK_MODEL
                    if live_reranker
                    else "fixture mock",
                    "verification": "fixture mock",
                    "means": averages,
                    "cases": cases,
                },
                indent=2,
            )
        )
    finally:
        async with engine.begin() as db:
            await db.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Compare recommendation methods on reviewed cases."
    )
    parser.add_argument(
        "--live-reranker",
        action="store_true",
        help="Send fixture issues to configured OpenRouter",
    )
    asyncio.run(main(parser.parse_args().live_reranker))
