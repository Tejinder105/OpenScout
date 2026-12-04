import asyncio
import json
import os
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.api.routes import agent as agent_route
from app.api.routes import auth
from app.api.routes import memory as memory_route
from app.config import settings
from app.database.connection import Base
from app.database.memory import get_profile, lock_owner, write_profile
from app.database.memory_models import (
    ChatReceipt,
    Conversation,
    PreferenceHistory,
    UserSession,
)
from app.database.models import Repository
from app.database.repository import upsert_issues
from app.main import app
from app.schemas.agent import AgentDecision
from app.schemas.issue import IssueData
from app.schemas.memory import (
    ConversationSummary,
    MemoryExtraction,
    PreferenceUpdate,
    ProfilePreferences,
)
from app.services import retrieval
from app.services.agent import tools as agent_tools
from app.services.agent.provider import ModelTurn, ProviderError, ToolCall
from app.services.memory import chat as memory_chat
from app.services.memory.context import input_tokens_left
from app.services.memory.merge import merge

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(
        not os.getenv("TEST_DATABASE_URL"), reason="requires PostgreSQL with pgvector"
    ),
]


class Scripted:
    def __init__(self, updates=(), *, search=False, fail=False):
        self.updates = list(updates)
        self.search = search
        self.fail = fail
        self.inputs = []
        self.calls = []

    async def respond(self, _instructions, items, schema, tools):
        self.inputs.append((schema, list(items)))
        if schema is MemoryExtraction:
            return ModelTurn(
                text=MemoryExtraction(
                    updates=self.updates, clarification_question=None
                ).model_dump_json()
            )
        if schema is ConversationSummary:
            return ModelTurn(
                text=ConversationSummary(
                    summary="Earlier turns discussed an old topic."
                ).model_dump_json()
            )
        assert schema is AgentDecision
        assert input_tokens_left(_instructions, items, tools) >= 0
        if self.fail:
            raise ProviderError("fixture provider unavailable")
        if self.search and items[-1].get("type") != "function_call_output":
            arguments = '{"query":"something new","mode":"keyword","limit":5}'
            assert {
                "search_issues",
                "get_user_preferences",
                "update_user_preferences",
            } <= {tool["name"] for tool in tools}
            self.calls.append("search_issues")
            return ModelTurn(
                calls=[ToolCall("search_issues", arguments, "search-1")],
                output=[
                    {
                        "type": "function_call",
                        "call_id": "search-1",
                        "name": "search_issues",
                        "arguments": arguments,
                    }
                ],
            )
        ids = []
        if self.search:
            ids = [
                row["issue_id"] for row in json.loads(items[-1]["output"])["candidates"]
            ]
        return ModelTurn(
            text=AgentDecision(
                status="results", candidate_ids=ids, clarification_question=None
            ).model_dump_json()
        )


@pytest_asyncio.fixture
async def integration(monkeypatch):
    engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
    schema = f"memory_test_{uuid4().hex}"
    sessions = async_sessionmaker(
        engine.execution_options(schema_translate_map={None: schema}),
        expire_on_commit=False,
    )
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema))
            scoped = await conn.execution_options(schema_translate_map={None: schema})
            await scoped.run_sync(Base.metadata.create_all)
        for module in (auth, memory_route, memory_chat, retrieval, agent_tools):
            monkeypatch.setattr(module, "AsyncSessionLocal", sessions)
        monkeypatch.setattr(settings, "RETRIEVAL_GITHUB_ENABLED", False)
        scripted = []

        async def run(user, request, key):
            model = scripted.pop(0) if scripted else Scripted()
            return await memory_chat.chat_with_memory(user, request, key, model)

        monkeypatch.setattr(agent_route, "chat_with_memory", run)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client, sessions, scripted
    finally:
        async with engine.begin() as conn:
            await conn.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()


async def signup(client, name="octocat"):
    result = await client.post("/api/auth/sessions", json={"github_username": name})
    assert result.status_code == 201
    assert result.headers["cache-control"] == "no-store"
    return result.json(), {"Authorization": f"Bearer {result.json()['access_token']}"}


async def chat(client, headers, text, *, conversation=None, key=None):
    payload = {"message": text}
    if conversation:
        payload["conversation_id"] = conversation
    return await client.post(
        "/api/agent/chat",
        json=payload,
        headers={
            **headers,
            **({"Idempotency-Key": key} if key else {}),
        },
    )


def update(field, value, text, operation="ADD", scope="persistent"):
    return PreferenceUpdate(
        field=field, operation=operation, value=value, evidence=text, scope=scope
    )


async def test_sessions_profiles_and_user_isolation(integration):
    client, sessions, _ = integration
    account, headers = await signup(client)
    other, other_headers = await signup(client)
    assert account["user_id"] != other["user_id"]
    async with sessions() as db:
        tokens = (await db.scalars(select(UserSession.token_hash))).all()
        assert auth.digest(account["access_token"]) in tokens
        assert account["access_token"] not in tokens

    assert (await client.get("/api/profile")).status_code == 401
    assert (
        await client.get("/api/profile", headers={"Authorization": "Basic dGVzdA=="})
    ).status_code == 401
    assert (
        await client.get(
            "/api/profile", headers={"Authorization": "Bearer osess_invalid"}
        )
    ).status_code == 401
    profile = (await client.get("/api/profile", headers=headers)).json()
    assert profile["profile_version"] == 1 and profile["skills"] == []
    patched = await client.patch(
        "/api/profile",
        json={
            "profile_version": 1,
            "updates": [
                {"field": "skills", "operation": "ADD", "value": ["Python", " python "]}
            ],
        },
        headers=headers,
    )
    assert patched.status_code == 200
    assert (
        patched.json()["skills"] == ["Python"]
        and patched.json()["profile_version"] == 2
    )
    stale = await client.patch(
        "/api/profile",
        json={
            "profile_version": 1,
            "updates": [{"field": "interests", "operation": "ADD", "value": ["AI"]}],
        },
        headers=headers,
    )
    assert stale.status_code == 409
    assert not (await client.get("/api/profile/history", headers=other_headers)).json()
    created = await client.post(
        "/api/conversations", json={"title": "Private to owner"}, headers=headers
    )
    cid = created.json()["id"]
    for suffix in ("", "/messages"):
        assert (
            await client.get(f"/api/conversations/{cid}{suffix}", headers=other_headers)
        ).status_code == 404
    assert (
        await chat(client, other_headers, "Read this", conversation=cid)
    ).status_code == 404
    assert (
        await client.patch(
            f"/api/conversations/{cid}", headers=other_headers, json={"title": "Other"}
        )
    ).status_code == 404
    assert (
        await client.delete(f"/api/conversations/{cid}", headers=other_headers)
    ).status_code == 404
    assert (
        await client.delete("/api/auth/session", headers=headers)
    ).status_code == 204
    assert (await client.get("/api/profile", headers=headers)).status_code == 401


async def test_chat_recall_across_conversations_and_real_retrieval(integration):
    client, sessions, models = integration
    _, headers = await signup(client)
    text = "I am interested in async. From now on, only recommend Python projects."
    models.append(
        Scripted(
            [
                update("interests", ["async"], "I am interested in async."),
                update(
                    "required_languages",
                    ["Python"],
                    "From now on, only recommend Python projects.",
                    "REPLACE",
                ),
            ]
        )
    )
    saved = await chat(client, headers, text, key="initial")
    assert saved.status_code == 200
    first = saved.json()
    assert first["profile_version"] == 2
    assert {item["field_name"] for item in first["preference_updates"]} == {
        "interests",
        "required_languages",
    }

    anon = await chat(client, {}, "Hello", conversation=first["conversation_id"])
    assert anon.status_code == 401
    assert (await chat(client, headers, text, key="initial")).json() == first
    assert (
        await chat(client, headers, "Changed text", key="initial")
    ).status_code == 409

    async with sessions.begin() as db:
        for identity, lang in ((1, "Python"), (2, "Rust")):
            repo = f"https://github.com/test/{lang.lower()}"
            db.add(
                Repository(
                    id=identity,
                    full_name=f"test/{lang.lower()}",
                    language=lang,
                    html_url=repo,
                )
            )
            await db.flush()
            instant = datetime.now(UTC)
            await upsert_issues(
                db,
                [
                    IssueData(
                        id=identity,
                        repository_id=identity,
                        title="Async retry",
                        number=1,
                        state="open",
                        labels=[],
                        assigned=False,
                        comments=0,
                        html_url=f"{repo}/issues/1",
                        created_at=instant,
                        updated_at=instant,
                    )
                ],
            )
    model = Scripted(search=True)
    models.append(model)
    subsequent = await chat(client, headers, "Find me something new.", key="second")
    assert subsequent.status_code == 200
    result = subsequent.json()
    assert result["conversation_id"] != first["conversation_id"]
    assert result["candidate_ids"] == [1]
    assert result["preferences"]["hard_requirements"]["required_languages"] == [
        "Python"
    ]
    context = next(items for schema, items in model.inputs if schema is AgentDecision)
    assert context[-1]["content"] == "Find me something new."
    assert all(text != item.get("content") for item in context)

    class PriorIssue(Scripted):
        async def respond(self, instructions, items, schema, tools):
            if schema is MemoryExtraction:
                return await super().respond(instructions, items, schema, tools)
            if items[-1].get("type") == "function_call_output":
                assert json.loads(items[-1]["output"])["issue"]["issue_id"] == 1
                return ModelTurn(
                    text=AgentDecision(
                        status="results", candidate_ids=[1], clarification_question=None
                    ).model_dump_json()
                )
            assert any(
                "Previous result references" in item["content"] for item in items
            )
            arguments = '{"issue_id":1}'
            return ModelTurn(
                calls=[ToolCall("get_issue_details", arguments, "detail-1")],
                output=[
                    {
                        "type": "function_call",
                        "call_id": "detail-1",
                        "name": "get_issue_details",
                        "arguments": arguments,
                    }
                ],
            )

    models.append(PriorIssue())
    followup = await chat(
        client,
        headers,
        "Tell me more about the first result.",
        conversation=result["conversation_id"],
    )
    assert followup.json()["candidate_ids"] == [1]
    assert (await client.get("/api/profile/history", headers=headers)).json()[0][
        "source_message_id"
    ]

    patched = await client.patch(
        f"/api/conversations/{first['conversation_id']}",
        headers=headers,
        json={"title": "Renamed", "is_archived": True},
    )
    assert patched.json()["title"] == "Renamed"
    assert (
        await chat(client, headers, "Continue", conversation=first["conversation_id"])
    ).status_code == 409
    assert (
        await client.get("/api/conversations?archived=true", headers=headers)
    ).json()[0]["id"] == first["conversation_id"]
    assert (
        await client.delete(
            f"/api/conversations/{first['conversation_id']}", headers=headers
        )
    ).status_code == 204
    assert (await chat(client, headers, text, key="initial")).status_code == 409
    assert all(
        row["source_message_id"] is None
        for row in (await client.get("/api/profile/history", headers=headers)).json()
    )
    assert (await client.get("/api/profile", headers=headers)).json()[
        "required_languages"
    ] == ["Python"]


async def test_temporary_context_redaction_and_summary_erasure(
    integration, monkeypatch
):
    client, sessions, models = integration
    monkeypatch.setattr(settings, "MEMORY_RECENT_MESSAGES_LIMIT", 2)
    monkeypatch.setattr(settings, "MEMORY_SUMMARY_TRIGGER_MESSAGES", 4)
    _, headers = await signup(client)
    text = "I also know Rust."
    models.append(Scripted([update("skills", ["Rust"], text)]))
    first = (await chat(client, headers, text)).json()
    cid = first["conversation_id"]

    temporary = "Only show Python issues for this search."
    model = Scripted(
        [update("required_languages", ["Python"], temporary, "REPLACE", "temporary")]
    )
    models.append(model)
    second = (await chat(client, headers, temporary, conversation=cid)).json()
    assert second["preferences"]["hard_requirements"]["required_languages"] == [
        "Python"
    ]
    assert not (await client.get("/api/profile", headers=headers)).json()[
        "required_languages"
    ]
    assert any(text in item["content"] for _, items in model.inputs for item in items)
    assert sum(item.get("content") == temporary for item in model.inputs[-1][1]) == 1

    secret_text = "My API_KEY=supersecretexample is sensitive."
    third = await chat(client, headers, secret_text, conversation=cid, key="third")
    assert third.status_code == 200
    async with sessions() as db:
        row = await db.get(Conversation, __import__("uuid").UUID(cid))
        assert row.summary and row.summary_through_message_id
    pagination = (
        await client.get(
            f"/api/conversations/{cid}/messages?limit=3&after_sequence=3",
            headers=headers,
        )
    ).json()
    assert [item["sequence_number"] for item in pagination] == [4, 5, 6]
    assert "[redacted credential]" in pagination[1]["content"]
    assert "supersecretexample" not in str(pagination)

    clear = await client.delete(
        "/api/profile/preferences?profile_version=2&field=skills", headers=headers
    )
    assert clear.status_code == 200 and clear.json()["skills"] == []
    assert (
        await chat(client, headers, secret_text, conversation=cid, key="third")
    ).status_code == 409
    history = (await client.get("/api/profile/history", headers=headers)).json()
    assert not any(
        "Rust" in str(item["previous_value"]) or "Rust" in str(item["new_value"])
        for item in history
    )
    model = Scripted()
    models.append(model)
    assert (
        await chat(client, headers, "Find me something new.", conversation=cid)
    ).status_code == 200
    assert not any(
        "Rust" in str(items) or "Earlier turns" in str(items)
        for _, items in model.inputs
    )
    async with sessions() as db:
        row = await db.get(Conversation, __import__("uuid").UUID(cid))
        assert row.summary is None
        receipts = (
            await db.scalars(
                select(ChatReceipt).where(ChatReceipt.idempotency_key == "third")
            )
        ).all()
        assert receipts[0].response is None


async def test_single_active_turn_and_profile_cas(integration):
    client, _sessions, models = integration
    _, headers = await signup(client)
    cid = (await client.post("/api/conversations", json={}, headers=headers)).json()[
        "id"
    ]
    started = asyncio.Event()
    resume = asyncio.Event()

    class WaitingModel(Scripted):
        async def respond(self, *args):
            if args[2] is MemoryExtraction:
                started.set()
                await resume.wait()
            return await super().respond(*args)

    models.append(WaitingModel())
    pending = asyncio.create_task(
        chat(client, headers, "Find issues.", conversation=cid, key="one")
    )
    try:
        await asyncio.wait_for(started.wait(), 5)
        assert (
            await chat(client, headers, "Find issues.", conversation=cid, key="one")
        ).status_code == 409
        assert (
            await chat(client, headers, "Other turn", conversation=cid, key="two")
        ).status_code == 409
        update_profile = await client.patch(
            "/api/profile",
            headers=headers,
            json={
                "profile_version": 1,
                "updates": [{"field": "skills", "operation": "ADD", "value": ["Go"]}],
            },
        )
        assert update_profile.status_code == 200
    finally:
        resume.set()
    assert (await pending).status_code == 409
    assert (
        await chat(client, headers, "New turn", conversation=cid)
    ).status_code == 200
    messages = (
        await client.get(f"/api/conversations/{cid}/messages", headers=headers)
    ).json()
    assert [(row["sequence_number"], row["role"]) for row in messages] == [
        (1, "user"),
        (2, "user"),
        (3, "assistant"),
    ]


async def test_provider_failure_and_database_rollback(integration):
    client, sessions, models = integration
    account, headers = await signup(client)
    text = "I also know Rust."
    models.append(Scripted([update("skills", ["Rust"], text)], fail=True))
    result = await chat(client, headers, text, key="failed")
    assert result.status_code == 503
    assert result.json()["profile_version"] == 1
    assert not (await client.get("/api/profile", headers=headers)).json()["skills"]
    cid = result.json()["conversation_id"]
    messages = (
        await client.get(f"/api/conversations/{cid}/messages", headers=headers)
    ).json()
    assert [row["role"] for row in messages] == ["user"]

    uid = __import__("uuid").UUID(account["user_id"])
    with pytest.raises(RuntimeError, match="forced rollback"):
        async with sessions.begin() as db:
            await lock_owner(db, uid)
            row = await get_profile(db, uid)
            projected = merge(
                ProfilePreferences.model_validate(row),
                [PreferenceUpdate(field="skills", operation="ADD", value=["Go"])],
            )
            await write_profile(db, uid, 1, projected)
            raise RuntimeError("forced rollback")
    async with sessions() as db:
        assert (await get_profile(db, uid)).profile_version == 1
        assert (await db.scalars(select(PreferenceHistory.id))).all() == []


async def test_gemini_provider_persists_memory_across_conversations(
    integration, monkeypatch
):
    from pydantic import SecretStr

    from app.services.agent.gemini import GEMINI_API_URL, GeminiClient

    client, _sessions, _models = integration
    monkeypatch.setattr(agent_route, "chat_with_memory", memory_chat.chat_with_memory)
    monkeypatch.setattr(settings, "AGENT_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SecretStr("mock-gemini"))
    requests = []
    message = "I know Python."

    def respond(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            result = {
                "updates": [update("skills", ["Python"], message).model_dump()],
                "clarification_question": None,
            }
        elif len(requests) == 3:
            assert '"skills":["Python"]' in payload["input"][0]["content"][0]["text"]
            result = {"updates": [], "clarification_question": None}
        else:
            result = {
                "status": "results",
                "candidate_ids": [],
                "clarification_question": None,
            }
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": json.dumps(result)}],
                    }
                ],
            },
        )

    monkeypatch.setattr(
        GeminiClient,
        "connect",
        staticmethod(
            lambda: httpx.AsyncClient(
                base_url=GEMINI_API_URL,
                transport=httpx.MockTransport(respond),
            )
        ),
    )
    _, headers = await signup(client)
    first = (await chat(client, headers, message)).json()
    second = (await chat(client, headers, "Hi again.")).json()
    assert first["profile_version"] == 2
    assert second["conversation_id"] != first["conversation_id"]
    assert second["preferences"]["technical_skills"] == ["Python"]
    assert len(requests) == 4
