from datetime import UTC, datetime

import pytest

from app.services.github import normalize_issue


@pytest.fixture
def raw_issue():
    return {
        "id": 101,
        "number": 5,
        "title": "Improve validation",
        "body": "Fix API errors",
        "state": "open",
        "labels": [{"name": "good first issue"}],
        "assignees": [],
        "comments": 2,
        "html_url": "https://github.com/owner/repo/issues/5",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
    }


def test_normalize_issue_maps_github_fields(raw_issue):
    issue = normalize_issue(raw_issue, repository_id=42)
    assert issue is not None
    assert (issue.id, issue.repository_id, issue.number) == (101, 42, 5)
    assert (issue.title, issue.body, issue.state) == (
        "Improve validation",
        "Fix API errors",
        "open",
    )
    assert issue.labels == ["good first issue"]
    assert issue.comments == 2
    assert issue.html_url == raw_issue["html_url"]
    assert issue.created_at == datetime(2026, 1, 1, tzinfo=UTC)
    assert issue.updated_at == datetime(2026, 1, 2, tzinfo=UTC)
    assert not issue.assigned


def test_normalize_issue_skips_pull_requests(raw_issue):
    raw_issue["pull_request"] = {}
    assert normalize_issue(raw_issue, repository_id=42) is None


def test_normalize_issue_defaults_optional_fields(raw_issue):
    raw_issue["body"] = None
    del raw_issue["labels"], raw_issue["assignees"], raw_issue["comments"]
    issue = normalize_issue(raw_issue, repository_id=42)
    assert issue is not None
    assert issue.body == ""
    assert issue.labels == []
    assert issue.comments == 0
    assert not issue.assigned


def test_normalize_issue_marks_assigned_issues(raw_issue):
    raw_issue["assignees"] = [{"login": "contributor"}]
    issue = normalize_issue(raw_issue, repository_id=42)
    assert issue is not None
    assert issue.assigned


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["public", "private", "malformed", "conditional_archived"]
)
async def test_snapshot_requires_current_repository_and_availability(raw_issue, case):
    import httpx

    from app.config import settings
    from app.services.github import GitHubClient, GitHubPrivateRepositoryError

    requests = []

    def respond(request):
        requests.append(request.url.path)
        if "/issues/" in request.url.path:
            if case == "conditional_archived":
                assert request.headers["If-None-Match"] == '"previous"'
                return httpx.Response(304)
            if case == "malformed":
                return httpx.Response(200, json=raw_issue)
            return httpx.Response(200, json={**raw_issue, "locked": False})
        return httpx.Response(
            200,
            json={
                "id": 42,
                "full_name": "owner/repo",
                "private": case == "private",
                "archived": case == "conditional_archived",
                "html_url": "https://github.com/owner/repo",
                "has_issues": True,
            },
        )

    async with GitHubClient() as github:
        await github.client.aclose()
        github.client = httpx.AsyncClient(
            base_url=settings.GITHUB_API_URL, transport=httpx.MockTransport(respond)
        )
        if case == "private":
            with pytest.raises(GitHubPrivateRepositoryError):
                await github.get_issue_snapshot("owner", "repo", 5, 42)
        elif case == "malformed":
            with pytest.raises(ValueError, match="availability"):
                await github.get_issue_snapshot("owner", "repo", 5, 42)
        elif case == "public":
            for _ in range(2):
                snapshot = await github.get_issue_snapshot("owner", "repo", 5, 42)
                assert snapshot.issue.id == 101
                assert snapshot.repository["private"] is False
            assert requests.count("/repos/owner/repo") == 1
        else:
            snapshot = await github.get_issue_snapshot(
                "owner", "repo", 5, 42, etag='"previous"'
            )
            assert snapshot.not_modified and snapshot.repository["archived"] is True
            assert requests.count("/repos/owner/repo") == 1
