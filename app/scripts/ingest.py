import argparse
import asyncio
import logging

import httpx

from app.database.connection import engine
from app.services.github import GitHubClient
from app.services.ingestion import ingest_repository

REPOSITORIES = [
    "fastapi/fastapi",
    "pydantic/pydantic",
    "langchain-ai/langchain",
    "langchain-ai/langgraph",
    "huggingface/transformers",
    "huggingface/accelerate",
    "django/django",
    "pallets/flask",
    "sqlalchemy/sqlalchemy",
    "encode/httpx",
    "pgvector/pgvector",
    "openai/openai-python",
    "microsoft/autogen",
    "scikit-learn/scikit-learn",
    "facebook/react",
]


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)

logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)


async def run(
    max_pages: int,
    repositories: list[str],
) -> int:

    total = 0
    failed = []

    try:
        async with GitHubClient() as github:
            for full_name in repositories:
                try:
                    count = await ingest_repository(
                        github,
                        full_name,
                        max_pages=max_pages,
                    )

                    total += count

                except RuntimeError as exc:
                    logger.error("%s", exc)
                    return 1

                except httpx.HTTPError:
                    failed.append(full_name)
                    logger.exception(
                        "GitHub request failed for %s",
                        full_name,
                    )

        logger.info(
            "Total issues processed: %s",
            total,
        )

        logger.info(
            "Failed repositories: %s",
            failed,
        )

        return 1 if failed else 0

    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--pages",
        type=int,
        default=2,
        help="Maximum GitHub pages per repository (default: 2).",
    )

    parser.add_argument(
        "--repo",
        action="append",
    )

    args = parser.parse_args()

    if args.pages < 1:
        parser.error("--pages must be positive")

    return asyncio.run(
        run(
            max_pages=args.pages,
            repositories=args.repo or REPOSITORIES,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
