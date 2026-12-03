from datetime import datetime

from pydantic import BaseModel, ConfigDict


class RepositoryData(BaseModel):
    id: int
    full_name: str
    description: str | None = None
    language: str | None = None
    stars: int = 0
    html_url: str


class IssueData(BaseModel):
    id: int
    repository_id: int
    number: int
    title: str
    body: str = ""
    state: str
    labels: list[str]
    assigned: bool
    comments: int
    html_url: str
    created_at: datetime
    updated_at: datetime


class IssueResponse(IssueData):
    model_config = ConfigDict(
        from_attributes=True
    )