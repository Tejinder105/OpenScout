"""Offline runtime evaluations using the real HTTP, SQL, and verification paths."""

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import perf_counter
from unittest.mock import patch

import httpx
from pydantic import SecretStr
from sqlalchemy import select, update

from app.api.routes import auth, feedback, memory
from app.config import settings
from app.database.models import GitHubIssue, Repository
from app.main import app
from app.schemas.agent import AgentDecision
from app.schemas.issue import IssueResponse
from app.schemas.memory import MemoryExtraction
from app.schemas.retrieval import RetrievalRepository, RetrievalRequest, RetrievedIssue
from app.schemas.search import SearchRequest
from app.services import retrieval, search
from app.services.agent.provider import ModelTurn, ToolCall
from app.services.github import GitHubClient, GitHubRateLimitError, github_http_client
from app.services.memory import chat
from app.services.recommendation import pipeline, verification
from app.telemetry import RequestTelemetry, current_telemetry
from scripts.day8_quality import latency
from scripts.evaluate_recommendations import FixtureRanker


class RuntimeModel:
    def __init__(self):
        self.calls = []
        self.reranker = FixtureRanker()

    async def respond(self, instructions, items, schema, tools):
        started = perf_counter()
        text = items[-1].get("content", "")
        name = None
        if schema is MemoryExtraction:
            updates = []
            if text == "Remember I know FastAPI.":
                updates = [
                    {
                        "field": "skills",
                        "operation": "ADD",
                        "value": ["FastAPI"],
                        "scope": "persistent",
                        "evidence": text,
                    }
                ]
            turn = ModelTurn(
                text=json.dumps({"updates": updates, "clarification_question": None})
            )
        elif schema is AgentDecision:
            if "Remember" in text:
                turn = ModelTurn(
                    text='{"status":"results","candidate_ids":[],"clarification_question":null}'
                )
            else:
                name = "recommend_issues"
                args = json.dumps(
                    {
                        "query": "FastAPI documentation",
                        "limit": 2,
                        "allow_github_discovery": False,
                    }
                )
                turn = ModelTurn(calls=[ToolCall(name, args, "fixture-recommend")])
        else:
            turn = await self.reranker.respond(instructions, items, schema, tools)
        self.calls.append(
            {
                "schema": schema.__name__,
                "tool": name,
                "elapsed_ms": (perf_counter() - started) * 1000,
            }
        )
        return turn


class FixtureGitHub:
    def __init__(self, snapshot):
        self.docs = {row["id"]: row for row in snapshot["issues"]}
        self.repos = {row["id"]: row for row in snapshot["repositories"]}
        self.mode = "open"
        self.issue_requests = 0
        self.repo_requests = 0
        self.search_requests = 0
        self.conditionals = 0
        self.now = datetime.now(UTC).isoformat()

    def repository(self, key):
        row = self.repos[key]
        return {
            **row,
            "private": False,
            "archived": False,
            "has_issues": True,
            "stargazers_count": row["stars"],
            "html_url": f"https://github.com/{row['full_name']}",
        }

    def issue(self, number):
        row = self.docs[number]
        repo = self.repos[row["repository_id"]]
        return {
            **row,
            "number": number,
            "state": "open",
            "locked": False,
            "assignees": [],
            "labels": [{"name": label} for label in row["labels"]],
            "created_at": self.now,
            "updated_at": self.now,
            "repository_url": f"https://api.github.com/repos/{repo['full_name']}",
            "html_url": f"https://github.com/{repo['full_name']}/issues/{number}",
        }

    def __call__(self, req):
        path = req.url.path
        if path == "/search/issues":
            self.search_requests += 1
            return httpx.Response(200, json={"items": [self.issue(1), self.issue(13)]})
        if "/issues/" not in path:
            self.repo_requests += 1
            name = path.removeprefix("/repos/").lower()
            return httpx.Response(
                200,
                json=self.repository(
                    next(
                        key
                        for key, value in self.repos.items()
                        if value["full_name"].lower() == name
                    )
                ),
            )
        self.issue_requests += 1
        condition = req.headers.get("If-None-Match")
        if condition:
            self.conditionals += 1
            if self.mode == "not_modified":
                return httpx.Response(304, headers={"ETag": condition})
        if self.mode in ("missing", "rate_limit", "failure"):
            return httpx.Response(
                {"missing": 404, "rate_limit": 429, "failure": 503}[self.mode],
                headers={"Retry-After": "120"},
            )
        issue = self.issue(int(path.rsplit("/", 1)[-1]))
        if self.mode == "closed":
            issue["state"] = "closed"
        elif self.mode == "assigned":
            issue["assignees"] = [{"login": "fixture"}]
        elif self.mode == "locked":
            issue["locked"] = True
        elif self.mode == "pull_request":
            issue["pull_request"] = {}
        elif self.mode == "archived":
            issue["repository"] = {
                **self.repository(issue["repository_id"]),
                "archived": True,
            }
        elif self.mode == "changed":
            issue["body"] += "\nVerified content revision."
        return httpx.Response(200, json=issue, headers={"ETag": '"fixture-v1"'})


async def measured(call):
    telemetry = RequestTelemetry()
    token = current_telemetry.set(telemetry)
    started = perf_counter()
    try:
        result = await call()
        return result, {
            "elapsed_ms": (perf_counter() - started) * 1000,
            **vars(telemetry),
        }
    finally:
        current_telemetry.reset(token)


async def database_comparison(sessions, gateway):
    samples = {}
    request = RetrievalRequest(mode="hybrid", query="FastAPI documentation", limit=10)
    for name, optimize in (("before", False), ("after", True)):
        samples[name] = []
        with patch.object(settings, "RETRIEVAL_EMBED_FIRST", optimize):
            for _ in range(12):
                page, timing = await measured(
                    lambda: retrieval.retrieve_issues(request)
                )
                samples[name].append(
                    {**timing, "ids": [row.issue.id for row in page.results]}
                )
    github = []
    async with sessions.begin() as db:
        await db.execute(
            update(Repository).where(Repository.id.in_((1, 4))).values(private=None)
        )
    for phase, keyword in (
        ("cold", "day8 seed probe"),
        ("warm_metadata", "day8 reuse probe"),
        ("warm_search_cache", "day8 reuse probe"),
    ):
        before = gateway.repo_requests + gateway.search_requests
        response, timing = await measured(
            lambda term=keyword: search.search_issues(
                SearchRequest(keywords=term, limit=2)
            )
        )
        github.append(
            {
                "phase": phase,
                "external_requests": gateway.repo_requests
                + gateway.search_requests
                - before,
                "result_count": response.count,
                **timing,
            }
        )
    return {
        "retrieval": {
            key: {
                "latency": latency([row["elapsed_ms"] for row in rows]),
                "db_counts": sorted({row["db_count"] for row in rows}),
                "samples": rows,
            }
            for key, rows in samples.items()
        },
        "identical_result_order": samples["before"][0]["ids"]
        == samples["after"][0]["ids"],
        "github_metadata_and_search_cache": github,
    }


async def signup(client):
    account = await client.post("/api/auth/sessions", json={})
    account.raise_for_status()
    return {"Authorization": f"Bearer {account.json()['access_token']}"}


async def end_to_end(client, model):
    owner, another = await signup(client), await signup(client)
    start = perf_counter()
    saved = await client.post(
        "/api/agent/chat", headers=owner, json={"message": "Remember I know FastAPI."}
    )
    saved.raise_for_status()
    saved_payload = saved.json()
    prompt = {
        "message": "Recommend FastAPI documentation issues for me",
        "conversation_id": saved_payload["conversation_id"],
    }
    headers = {**owner, "Idempotency-Key": "day8-evaluation-request"}
    result = await client.post("/api/agent/chat", headers=headers, json=prompt)
    result.raise_for_status()
    answer = result.json()
    exposed = answer["recommendation"]
    recommendations = exposed["recommendations"]
    item_id = recommendations[0]["recommendation_item_id"] if recommendations else None
    replay = await client.post("/api/agent/chat", headers=headers, json=prompt)
    profile = (await client.get("/api/profile", headers=owner)).json()
    unrelated = (await client.get("/api/profile", headers=another)).json()
    wrong_user = await client.get(
        f"/api/conversations/{saved_payload['conversation_id']}", headers=another
    )

    feedback_body = {
        "recommendation_item_id": item_id,
        "feedback_type": "not_interested",
    }
    created = await client.post("/api/feedback", headers=owner, json=feedback_body)
    denied = await client.post("/api/feedback", headers=another, json=feedback_body)
    with patch.object(settings, "FEEDBACK_PERSONALIZATION_ENABLED", True):
        query = {
            "query": "FastAPI documentation",
            "limit": 5,
            "allow_github_discovery": False,
        }
        filtered = await client.post("/api/recommendations", headers=owner, json=query)
        unaffected = await client.post(
            "/api/recommendations", headers=another, json=query
        )
    ids = [row["issue_id"] for row in recommendations]
    filtered_ids = [
        row["issue_id"] for row in filtered.json().get("recommendations", [])
    ]
    unaffected_ids = [
        row["issue_id"] for row in unaffected.json().get("recommendations", [])
    ]
    scenarios = {
        "persisted_skill": "FastAPI" in profile["skills"],
        "skill_isolation": "FastAPI" not in unrelated["skills"],
        "conversation_ownership": wrong_user.status_code == 404,
        "personalized_rank_and_exposure": exposed["ranking_method"]
        == "personalized_llm"
        and bool(exposed["recommendation_run_id"] and item_id),
        "all_results_verified": bool(ids)
        and all(
            row["availability"]["status"] == "verified_open_unassigned"
            for row in recommendations
        ),
        "all_results_grounded": bool(ids)
        and all(
            row["explanation"] and row["explanation"]["evidence"]
            for row in recommendations
        ),
        "idempotent_exposure": replay.status_code == 200
        and replay.json()["recommendation"]["recommendation_run_id"]
        == exposed["recommendation_run_id"],
        "feedback_created": created.status_code == 201,
        "feedback_ownership": denied.status_code == 404,
        "feedback_personalization_isolated": bool(ids)
        and ids[0] not in filtered_ids
        and ids[0] in unaffected_ids,
    }
    return {
        "checks": scenarios,
        "observed_stages": list(model.calls),
        "elapsed_ms": (perf_counter() - start) * 1000,
    }


async def load(client):
    results = []
    headers = await signup(client)
    payload = {
        "query": "FastAPI documentation",
        "limit": 2,
        "allow_github_discovery": False,
    }
    for concurrency in (1, 5, 10, 20):

        async def request():
            start = perf_counter()
            response = await client.post(
                "/api/recommendations", headers=headers, json=payload
            )
            return (
                (perf_counter() - start) * 1000,
                response.status_code,
                len(response.json().get("recommendations", [])),
            )

        start = perf_counter()
        records = []
        for _ in range(3):
            records.extend(
                await asyncio.gather(*(request() for _ in range(concurrency)))
            )
        results.append(
            {
                "concurrency": concurrency,
                "latency": latency([row[0] for row in records]),
                "throughput_per_second": round(
                    len(records) / (perf_counter() - start), 2
                ),
                "errors": sum(row[1] != 200 for row in records),
                "recommendations_returned": sum(row[2] for row in records),
            }
        )
    return results


async def availability(sessions, gateway):
    now = datetime.fromisoformat(gateway.now)
    results = []
    query = (
        select(GitHubIssue, Repository)
        .join(Repository, Repository.id == GitHubIssue.repository_id)
        .where(GitHubIssue.id == 1)
    )
    async with sessions() as db:
        issue, repository = (await db.execute(query)).one()
        original = RetrievedIssue(
            issue=IssueResponse.model_validate(issue),
            repository=RetrievalRepository.model_validate(
                repository, from_attributes=True
            ),
            synced_at=issue.synced_at,
        )
    async with GitHubClient() as github:
        for mode, expected in (
            ("open", "verified_open_unassigned"),
            ("cache", "verified_open_unassigned"),
            ("not_modified", "verified_open_unassigned"),
            ("closed", "closed"),
            ("assigned", "assigned"),
            ("locked", "locked"),
            ("missing", "not_found_or_inaccessible"),
            ("pull_request", "ineligible"),
            ("archived", "ineligible"),
            ("rate_limit", "rate_limited"),
            ("failure", "verification_failed"),
            ("changed", "verified_open_unassigned"),
        ):
            if mode not in ("cache", "not_modified"):
                async with sessions.begin() as db:
                    await db.execute(
                        update(GitHubIssue)
                        .where(GitHubIssue.id == 1)
                        .values(
                            verification=None,
                            updated_at=now,
                            state="open",
                            locked=False,
                            assigned=False,
                        )
                    )
                    await db.execute(
                        update(Repository)
                        .where(Repository.id == 1)
                        .values(archived=False)
                    )
            gateway.mode = mode
            start = perf_counter()
            previous = gateway.issue_requests
            try:
                if mode == "not_modified":
                    with patch.object(settings, "VERIFICATION_CACHE_TTL_SECONDS", 0):
                        result, latest = await verification.verify_candidate(
                            github, original
                        )
                else:
                    result, latest = await verification.verify_candidate(
                        github, original
                    )
                status, source = result.status, result.source
            except GitHubRateLimitError:
                status, source, latest = "rate_limited", None, original
            changed = mode == "changed" and verification.issue_hash(
                latest.issue
            ) != verification.issue_hash(original.issue)
            results.append(
                {
                    "mode": mode,
                    "expected": expected,
                    "actual": status,
                    "source": source,
                    "passed": status == expected
                    and (
                        changed
                        if mode == "changed"
                        else source == "cache"
                        if mode == "cache"
                        else True
                    ),
                    "external_requests": gateway.issue_requests - previous,
                    "elapsed_ms": (perf_counter() - start) * 1000,
                }
            )
    gateway.mode = "open"
    return {
        "cases": results,
        "correct": sum(row["passed"] for row in results),
        "false_verified": sum(
            row["actual"] == "verified_open_unassigned"
            and row["expected"] != row["actual"]
            for row in results
        ),
        "conditional_requests": gateway.conditionals,
        "latency": latency([row["elapsed_ms"] for row in results]),
    }


@asynccontextmanager
async def fake_connection(model):
    yield model


async def runtime(sessions, snapshot):
    from contextlib import ExitStack

    model, gateway = RuntimeModel(), FixtureGitHub(snapshot)

    class FakeProvider:
        def __new__(cls, sdk, **_kwargs):
            return sdk

        @staticmethod
        def connect(**_kwargs):
            return fake_connection(model)

    async with httpx.AsyncClient(
        base_url=settings.GITHUB_API_URL, transport=httpx.MockTransport(gateway)
    ) as github:
        token = github_http_client.set(github)
        try:
            with ExitStack() as stack:
                for module in (
                    auth,
                    feedback,
                    memory,
                    chat,
                    pipeline,
                    retrieval,
                    search,
                    verification,
                ):
                    stack.enter_context(
                        patch.object(module, "AsyncSessionLocal", sessions)
                    )
                for target, attr, value in (
                    (app.state, "github_http", github),
                    (chat, "connect_model", lambda: fake_connection(model)),
                    (pipeline, "OpenRouterClient", FakeProvider),
                    (settings, "OPENROUTER_API_KEY", SecretStr("offline-fixture")),
                    (settings, "EXPENSIVE_REQUESTS_PER_MINUTE", 10000),
                ):
                    stack.enter_context(patch.object(target, attr, value, create=True))
                compare = await database_comparison(sessions, gateway)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app), base_url="http://test"
                ) as client:
                    e2e = await end_to_end(client, model)
                    loading = await load(client)
                checks = await availability(sessions, gateway)
        finally:
            github_http_client.reset(token)
    return {
        "optimization": compare,
        "end_to_end": e2e,
        "load": loading,
        "verification": checks,
    }
