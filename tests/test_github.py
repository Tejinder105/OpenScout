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
