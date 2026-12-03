import asyncio
import logging

import httpx

from app.database.connection import engine
from app.services.github import (
    GitHubClient,
    GitHubIssuePageLimitError,
    GitHubRateLimitError,
)
from app.services.synchronization import get_repositories_for_sync, sync_repository

logger = logging.getLogger(__name__)


async def run() -> int:
    total = 0
    failures = []
    try:
        repositories = await get_repositories_for_sync()
        logger.info("Repositories due for sync: %s", len(repositories))
        async with GitHubClient() as github:
            for repository in repositories:
                try:
                    total += await sync_repository(github, repository)
                except GitHubRateLimitError:
                    failures.append(repository.full_name)
                    logger.warning(
                        "GitHub rate limit reached; stopping synchronization"
                    )
                    break
                except GitHubIssuePageLimitError as exc:
                    failures.append(repository.full_name)
                    logger.warning("%s; checkpoint retained", exc)
                except httpx.HTTPError:
                    failures.append(repository.full_name)
                    logger.exception(
                        "GitHub request failed for %s", repository.full_name
                    )
                except ValueError:
                    failures.append(repository.full_name)
                    logger.warning(
                        "Invalid GitHub data for %s; checkpoint retained",
                        repository.full_name,
                    )

        logger.info("Total issues refreshed: %s", total)
        logger.info("Failed repositories: %s", failures)
        return 1 if failures else 0
    finally:
        await engine.dispose()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    raise SystemExit(asyncio.run(run()))
