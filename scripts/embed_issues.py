import argparse
import asyncio
import logging
from time import perf_counter

from app.config import settings
from app.database.connection import engine
from app.services.embedding_pipeline import process_embeddings

logger = logging.getLogger(__name__)


def positive_integer(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


async def run(args: argparse.Namespace) -> int:
    started_at = perf_counter()
    try:
        metrics = await process_embeddings(
            batch_size=args.batch_size,
            max_issues=args.max_issues,
            dry_run=args.dry_run,
        )
    except Exception:
        logger.exception("Embedding worker failed")
        return 1
    finally:
        await engine.dispose()

    elapsed = perf_counter() - started_at
    logger.info(
        "%sselected=%d generated=%d stored=%d reused=%d stale_discarded=%d failed=%d "
        "total_seconds=%.3f average_seconds_per_issue=%.3f",
        "Dry run: " if args.dry_run else "",
        metrics.selected,
        metrics.generated,
        metrics.stored,
        metrics.reused,
        metrics.discarded,
        metrics.failed,
        elapsed,
        elapsed / metrics.selected if metrics.selected else 0.0,
    )
    return int(metrics.failed > 0)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate embeddings for eligible GitHub issues."
    )
    parser.add_argument(
        "--batch-size",
        type=positive_integer,
        default=settings.EMBEDDING_DB_BATCH_SIZE,
        help="database batch size (defaults to EMBEDDING_DB_BATCH_SIZE)",
    )
    parser.add_argument(
        "--max-issues",
        type=positive_integer,
        help="maximum issues to attempt this run",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="count pending issues without inference or writes",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        logger.info("Embedding worker interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
