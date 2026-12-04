import json
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import SecretStr

from app.config import settings
from app.main import app
from app.schemas.agent import AgentDecision
from app.services.agent.gemini import GEMINI_API_URL, GeminiClient
from app.services.agent.provider import ProviderError, configured_model

pytestmark = pytest.mark.asyncio


def output(data):
    return {
        "type": "model_output",
        "content": [{"type": "text", "text": json.dumps(data)}],
    }


async def test_gemini_chat_replays_tool_steps_and_uses_structured_output(monkeypatch):
    monkeypatch.setattr(settings, "AGENT_PROVIDER", "gemini")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "gemini-3.5-flash-lite")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", SecretStr("test-gemini-key"))
    monkeypatch.setattr(
        "app.services.agent.tools.GitHubClient.get_public_profile",
        AsyncMock(return_value={"login": "octocat", "public_repos": 8}),
    )
    requests = []
    thought = {"type": "thought", "signature": "opaque-thought-signature"}
    call = {
        "type": "function_call",
        "id": "call-gemini-1",
        "name": "get_github_profile",
        "arguments": {"username": "octocat", "repository_limit": 0},
        "signature": "opaque-call-signature",
    }

    def respond(request):
        assert request.url.path == "/v1beta/interactions"
        assert (
            not request.url.query
            and request.headers["x-goog-api-key"] == "test-gemini-key"
        )
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["model"] == configured_model() == "gemini-3.5-flash-lite"
        assert payload["store"] is False
        assert payload["response_format"]["mime_type"] == "application/json"
        assert payload["response_format"]["schema"]["additionalProperties"] is False
        match len(requests):
            case 1:
                assert "tools" not in payload
                steps = [output({"preferences": {}, "clarification_question": None})]
                return httpx.Response(200, json={"status": "completed", "steps": steps})
            case 2:
                assert "strict" not in payload["tools"][0]
                assert all(tool["type"] == "function" for tool in payload["tools"])
                return httpx.Response(
                    200, json={"status": "requires_action", "steps": [thought, call]}
                )
            case 3:
                assert payload["input"][-3:-1] == [thought, call]
                result = payload["input"][-1]
                assert result["type"] == "function_result"
                assert result["name"] == "get_github_profile"
                assert result["call_id"] == call["id"]
                assert (
                    json.loads(result["result"][0]["text"])["public_repositories"] == 8
                )
                steps = [
                    output(
                        {
                            "status": "no_results",
                            "candidate_ids": [],
                            "clarification_question": None,
                        }
                    )
                ]
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "steps": steps,
                        "usage": {"total_input_tokens": 123, "total_output_tokens": 21},
                    },
                )
            case _:
                raise AssertionError("Unexpected Gemini request")

    monkeypatch.setattr(
        GeminiClient,
        "connect",
        staticmethod(
            lambda: httpx.AsyncClient(
                base_url=GEMINI_API_URL,
                headers={"x-goog-api-key": "test-gemini-key"},
                transport=httpx.MockTransport(respond),
            )
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        result = await client.post(
            "/api/agent/chat",
            json={
                "message": "How many public repositories does octocat have?",
                "github_username": "octocat",
                "conversation": [
                    {"role": "assistant", "content": "I can look that up."}
                ],
            },
        )
    assert result.status_code == 200
    assert "octocat has 8 public repositories" in result.json()["message"]
    assert requests[1]["input"][0]["type"] == "model_output"


@pytest.mark.parametrize(
    ("status", "steps", "expected"),
    [
        (
            200,
            [
                {
                    "type": "function_call",
                    "name": "bad",
                    "id": "bad",
                    "arguments": "{broken",
                }
            ],
            "Invalid Gemini function call",
        ),
        (429, [], "HTTP 429"),
    ],
)
async def test_gemini_errors_are_controlled(status, steps, expected):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            status,
            json={
                "status": "requires_action",
                "steps": steps,
                "error": "secret service payload",
            },
        )
    )
    async with httpx.AsyncClient(
        base_url=GEMINI_API_URL, transport=transport
    ) as client:
        with pytest.raises(ProviderError, match=expected) as failure:
            await GeminiClient(client).respond(
                "Test", [{"role": "user", "content": "Test"}], AgentDecision, []
            )
    assert "secret service payload" not in str(failure.value)


async def test_gemini_retries_a_transient_provider_failure_once():
    calls = []

    def respond(request):
        calls.append(request.content)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "steps": [
                    output(
                        {
                            "status": "no_results",
                            "candidate_ids": [],
                            "clarification_question": None,
                        }
                    ),
                ],
            },
        )

    async with httpx.AsyncClient(
        base_url=GEMINI_API_URL, transport=httpx.MockTransport(respond)
    ) as client:
        turn = await GeminiClient(client).respond(
            "Test", [{"role": "user", "content": "Test"}], AgentDecision, []
        )
    assert turn.completed
    assert len(calls) == 2 and calls[0] == calls[1]
