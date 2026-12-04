"""Run bounded maintenance jobs with one PostgreSQL session lock."""

import argparse
import asyncio
import logging
import sys
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings

logger = logging.getLogger(__name__)
LOCK_ID = 1398476103
JOBS = {
    "sync": ("scripts.sync", "--max-repositories", "30", "--max-requests", "200"),
    "embed": ("scripts.embed_issues", "--max-issues", "100"),
    "cleanup": ("scripts.cleanup", "--apply"),
    "ingest": (
        "scripts.ingest",
        "--pages",
        "1",
        "--repo",
        "fastapi/fastapi",
        "--repo",
        "pydantic/pydantic",
        "--repo",
        "encode/httpx",
        "--repo",
        "pgvector/pgvector",
    ),
}


async def run_job(name: str) -> bool:
    logger.info("maintenance_start job=%s", name)
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", *JOBS[name])
    try:
        status = await asyncio.wait_for(process.wait(), timeout=600)
    except TimeoutError:
        if process.returncode is None:
            process.kill()
        await process.wait()
        logger.error("maintenance_timeout job=%s", name)
        return False
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    logger.info("maintenance_finish job=%s exit=%d", name, status)
    return status == 0


async def run(mode: str) -> int:
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            locked = await connection.scalar(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_ID}
            )
            await connection.commit()
            if not locked:
                logger.info("maintenance_skipped reason=lock_held")
                return 1 if mode == "seed" else 0

            if mode == "auto":
                now = datetime.now(UTC)
                jobs = (
                    ("sync", "embed", "cleanup")
                    if now.hour == 2 and now.minute < 40
                    else ("embed",)
                )
            elif mode == "seed":
                jobs = ("ingest", "embed")
            else:
                jobs = (mode,)
            failed = False
            for job in jobs:
                if not await run_job(job):
                    failed = True
                    if mode == "seed":
                        break
            return int(failed)
    finally:
        # NullPool closes the connection, releasing the session lock even on failure.
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("auto", "sync", "embed", "cleanup", "seed"))
    parser.add_argument("--apply", action="store_true", help="Confirm one-off seeding.")
    args = parser.parse_args()
    if args.mode == "seed" and not args.apply:
        parser.error("seeding requires --apply")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    for library in ("httpx", "httpcore"):
        logging.getLogger(library).setLevel(logging.WARNING)
    return asyncio.run(run(args.mode))


if __name__ == "__main__":
    raise SystemExit(main())
