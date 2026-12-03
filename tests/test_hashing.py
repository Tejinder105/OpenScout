from app.utils.hashing import generate_cache_key, generate_content_hash


def test_identical_content_has_same_hash():
    first = generate_content_hash("Improve validation", "Fix API errors")
    second = generate_content_hash("Improve validation", "Fix API errors")
    assert first == second


def test_changed_title_changes_hash():
    first = generate_content_hash("Fix bug", "API error")
    second = generate_content_hash("Fix validation bug", "API error")
    assert first != second


def test_changed_body_changes_hash():
    first = generate_content_hash("Fix bug", "API error")
    second = generate_content_hash("Fix bug", "Validation error")
    assert first != second


def test_missing_body_matches_empty_body():
    assert generate_content_hash("Fix bug", None) == generate_content_hash(
        "Fix bug", ""
    )


def test_identical_search_has_same_cache_key():
    query = "is:issue is:public"
    assert generate_cache_key(query, 50) == generate_cache_key(query, 50)


def test_cache_key_depends_on_query_and_limit():
    query = "is:issue is:public"
    original = generate_cache_key(query, 50)
    assert original != generate_cache_key(f'{query} language:"Python"', 50)
    assert original != generate_cache_key(query, 100)
