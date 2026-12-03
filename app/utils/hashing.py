import hashlib


def build_issue_text(
    title: str,
    body: str | None,
) -> str:
    return f"{title}\n{body or ''}"


def generate_content_hash(
    title: str,
    body: str | None,
) -> str:

    content = build_issue_text(title, body)

    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def generate_cache_key(
    query: str,
    limit: int,
) -> str:

    content = f"v1:{limit}:{query}"

    return hashlib.sha256(content.encode("utf-8")).hexdigest()
