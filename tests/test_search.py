import pytest
from pydantic import ValidationError

from app.config import settings
from app.schemas.search import SearchRequest
from app.services.search import extract_repository_name


def test_default_search():
    query = SearchRequest().build_query().split()
    assert query == ["is:issue", "is:open", "is:public", "no:assignee"]


def test_language_filter():
    assert 'language:"Python"' in SearchRequest(language="Python").build_query()


def test_label_filter():
    query = SearchRequest(label="good first issue").build_query()
    assert 'label:"good first issue"' in query


def test_keywords_are_normalized_and_quoted():
    query = SearchRequest(keywords="  API\t validation  ").build_query()
    assert query.endswith('"API" "validation"')


def test_search_rejects_qualifier_and_quote_injection():
    for filters in (
        {"keywords": "repo:owner/private"},
        {"language": 'Python"'},
        {"label": "help\\wanted"},
    ):
        with pytest.raises(ValidationError, match="Unsupported search characters"):
            SearchRequest(**filters)


def test_search_limit_must_be_within_configured_range():
    assert SearchRequest(limit=1).limit == 1
    assert (
        SearchRequest(limit=settings.SEARCH_MAX_LIMIT).limit
        == settings.SEARCH_MAX_LIMIT
    )
    for limit in (0, settings.SEARCH_MAX_LIMIT + 1):
        with pytest.raises(ValidationError, match="limit"):
            SearchRequest(limit=limit)


def test_extract_repository_name():
    url = "https://api.github.com/repos/FastAPI/FastAPI"
    assert extract_repository_name(url) == "fastapi/fastapi"


def test_extract_repository_name_rejects_other_hosts():
    with pytest.raises(RuntimeError, match="Unexpected repository URL"):
        extract_repository_name("https://example.com/repos/fastapi/fastapi")


def test_extract_repository_name_rejects_non_repository_paths():
    with pytest.raises(RuntimeError, match="Unexpected repository URL"):
        extract_repository_name("https://api.github.com/repos/fastapi/fastapi/issues")
