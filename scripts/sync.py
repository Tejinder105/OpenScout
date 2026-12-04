import argparse
import asyncio
import logging

import httpx

from app.database.connection import engine
from app.services.github import (
    GitHubBudgetExceeded,
    GitHubClient,
    GitHubIssuePageLimitError,
    GitHubRateLimitError,
    GitHubRequestBudget,
    github_request_budget,
)
from app.services.synchronization import get_repositories_for_sync, sync_repository

logger = logging.getLogger(__name__)


async def run(max_repositories: int | None = None, max_requests: int = 500) -> int:
    total = 0
    failures = []
    budget = github_request_budget.set(GitHubRequestBudget(max_requests))
    try:
        repositories = await get_repositories_for_sync(max_repositories)
        logger.info("Repositories due for sync: %s", len(repositories))
        async with GitHubClient() as github:
            for repository in repositories:
                try:
                    total += await sync_repository(github, repository)
                except (GitHubRateLimitError, GitHubBudgetExceeded):
                    failures.append(repository.full_name)
                    logger.warning(
                        "GitHub request limit reached; stopping synchronization"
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
        github_request_budget.reset(budget)
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Refresh tracked GitHub repositories.")
    parser.add_argument("--max-repositories", type=int)
    parser.add_argument("--max-requests", type=int, default=500)
    args = parser.parse_args()
    if (
        args.max_repositories is not None and args.max_repositories < 1
    ) or args.max_requests < 1:
        parser.error("limits must be positive")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    raise SystemExit(asyncio.run(run(args.max_repositories, args.max_requests)))
