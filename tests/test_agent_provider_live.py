import os

import httpx
import pytest

from app.main import app
from app.services.agent.provider import provider_key_configured

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_REAL_AGENT_TEST") != "1" or not provider_key_configured(),
    reason="requires explicit opt-in and the selected provider's API key",
)


@pytest.mark.asyncio
async def test_live_native_profile_tool():
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/agent/chat",
            json={
                "message": "How many public repositories does the GitHub user octocat have? Please look up the public profile.",
                "github_username": "octocat",
            },
        )
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "results"
    assert "octocat has" in result["message"]
    assert not result["candidate_ids"]
