from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.models import GitHubIssue, Repository
from app.database.repository import upsert_issues, upsert_repository
from app.schemas.issue import IssueData, IssueResponse, RepositoryData
from app.schemas.recommendation import AvailabilityVerification, Recommendation, Status
from app.schemas.retrieval import RetrievalRepository, RetrievedIssue
from app.services.github import GitHubClient, GitHubPrivateRepositoryError
from app.utils.hashing import generate_content_hash


class CachedCheck(BaseModel):
    version: Literal[2]
    status: Status
    checked_at: datetime
    etag: str | None = None
    content_hash: str
    issue_sync: datetime
    repo_sync: datetime

    def is_current(self, candidate: RetrievedIssue) -> bool:
        return (
            self.issue_sync == candidate.synced_at
            and self.repo_sync == candidate.repository.synced_at
            and self.content_hash == issue_hash(candidate.issue)
            and self.checked_at <= datetime.now(UTC)
            and self.status != "verification_failed"
        )

    def is_fresh(self, now: datetime) -> bool:
        return now - self.checked_at < timedelta(
            seconds=settings.VERIFICATION_CACHE_TTL_SECONDS
        )


def issue_hash(issue: IssueData) -> str:
    return generate_content_hash(issue.title, issue.body)


def classify(
    issue: IssueData | None, expected: IssueData, repository: dict | None = None
) -> Status:
    if (
        issue is None
        or issue.id != expected.id
        or issue.number != expected.number
        or issue.repository_id != expected.repository_id
    ):
        return "ineligible"
    if issue.state == "closed":
        return "closed"
    if issue.state != "open":
        return "ineligible"
    if issue.assigned:
        return "assigned"
    if issue.locked:
        return "locked"
    if repository and (
        repository.get("id", expected.repository_id) != expected.repository_id
        or repository.get("private") is True
        or repository.get("archived") is True
        or repository.get("has_issues") is False
    ):
        return "ineligible"
    return "verified_open_unassigned"


def updated_repository(
    current: RetrievalRepository, remote: dict | None
) -> RepositoryData | None:
    if not remote or remote.get("id") != current.id:
        return None
    original = RepositoryData.model_validate(current.model_dump())
    values = original.model_dump()
    for name in (
        "full_name",
        "description",
        "language",
        "html_url",
        "archived",
        "private",
        "has_issues",
        "pushed_at",
    ):
        if name in remote and (
            remote[name] is not None or name in {"description", "language"}
        ):
            values[name] = remote[name]
    if "stargazers_count" in remote:
        values["stars"] = remote["stargazers_count"]
    elif "stars" in remote:
        values["stars"] = remote["stars"]
    latest = RepositoryData.model_validate(values)
    return latest if latest != original else None


async def read_candidate(session, issue_id: int, *, lock: bool = False):
    statement = (
        select(GitHubIssue, Repository)
        .join(Repository, GitHubIssue.repository_id == Repository.id)
        .where(GitHubIssue.id == issue_id)
    )
    if lock:
        statement = statement.with_for_update(of=(GitHubIssue, Repository))
    return (await session.execute(statement)).one_or_none()


def candidate_view(row, original: RetrievedIssue) -> RetrievedIssue:
    issue, repo = row
    return original.model_copy(
        update={
            "issue": IssueResponse.model_validate(issue),
            "repository": RetrievalRepository.model_validate(
                repo, from_attributes=True
            ),
            "synced_at": issue.synced_at,
        }
    )


def check_view(
    status: Status, now: datetime, source: Literal["github", "cache", "failed"]
) -> AvailabilityVerification:
    return AvailabilityVerification(status=status, checked_at=now, source=source)


def current_check(row, candidate: RetrievedIssue) -> CachedCheck | None:
    if not row[0].verification:
        return None
    try:
        saved = CachedCheck.model_validate(row[0].verification)
        return saved if saved.is_current(candidate) else None
    except ValidationError:
        return None


def replay_is_current(recommendation: Recommendation, row) -> bool:
    if row is None:
        return False
    issue, repo = row
    candidate = RetrievedIssue(
        issue=IssueResponse.model_validate(issue),
        repository=RetrievalRepository.model_validate(repo, from_attributes=True),
        synced_at=issue.synced_at,
    )
    check = current_check(row, candidate)
    return bool(
        check
        and check.status == "verified_open_unassigned"
        and check.is_fresh(datetime.now(UTC))
        and check.checked_at == recommendation.availability.checked_at
    )


async def verify_candidate(
    github: GitHubClient, original: RetrievedIssue
) -> tuple[AvailabilityVerification, RetrievedIssue]:
    issue_id = original.issue.id
    now = datetime.now(UTC)
    async with AsyncSessionLocal() as session:
        row = await read_candidate(session, issue_id)
        if row is None:
            return check_view("not_found_or_inaccessible", now, "failed"), original
        current = candidate_view(row, original)
        cached = current_check(row, current)
    if cached and cached.is_fresh(now):
        return check_view(cached.status, cached.checked_at, "cache"), current

    owner, repo = current.repository.full_name.split("/", 1)
    etag = cached.etag if cached else None
    remote = None
    remote_repository = None
    try:
        snapshot = await github.get_issue_snapshot(
            owner, repo, current.issue.number, current.repository.id, etag=etag
        )
        if snapshot.not_modified:
            if not cached or not etag:
                raise ValueError("Unsolicited conditional response")
            status = cached.status
            if status == "verified_open_unassigned":
                status = classify(current.issue, current.issue, snapshot.repository)
        else:
            remote = snapshot.issue
            status = classify(remote, current.issue, snapshot.repository)
        remote_repository = updated_repository(current.repository, snapshot.repository)
        etag = snapshot.etag
    except GitHubPrivateRepositoryError as exc:
        if exc.repository_id != current.repository.id:
            return check_view(
                "verification_failed", datetime.now(UTC), "failed"
            ), current
        status = "ineligible"
        etag = None
        remote_repository = updated_repository(
            current.repository, {"id": exc.repository_id, "private": True}
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (401, 403, 404, 410, 451):
            return check_view(
                "verification_failed", datetime.now(UTC), "failed"
            ), current
        status = "not_found_or_inaccessible"
        etag = None
    except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
        return check_view("verification_failed", datetime.now(UTC), "failed"), current

    checked = datetime.now(UTC)
    async with AsyncSessionLocal.begin() as session:
        row = await read_candidate(session, issue_id, lock=True)
        if row is None:
            return check_view("ineligible", checked, "github"), current
        latest = candidate_view(row, original)
        if (
            latest.synced_at != current.synced_at
            or latest.repository.synced_at != current.repository.synced_at
        ):
            return check_view("verification_failed", checked, "failed"), latest
        if (
            remote is not None
            and remote.id == issue_id
            and remote.number == latest.issue.number
        ):
            if remote.updated_at < latest.issue.updated_at:
                return check_view("verification_failed", checked, "failed"), latest
            await upsert_issues(session, [remote])
            await session.refresh(row[0])
        if remote_repository is not None:
            await upsert_repository(session, remote_repository)
            await session.refresh(row[1])
        latest = candidate_view(row, original)
        row[0].verification = CachedCheck(
            version=2,
            status=status,
            checked_at=checked,
            etag=etag,
            content_hash=issue_hash(latest.issue),
            issue_sync=latest.synced_at,
            repo_sync=latest.repository.synced_at,
        ).model_dump(mode="json")
    return check_view(status, checked, "github"), latest
