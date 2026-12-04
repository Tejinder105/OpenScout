from contextvars import ContextVar
from dataclasses import dataclass
from time import perf_counter

from sqlalchemy import event


@dataclass
class RequestTelemetry:
    db_count: int = 0
    db_ms: float = 0
    github_requests: int = 0
    github_rate_limits: int = 0
    llm_requests: int = 0
    search_cache_hits: int = 0
    search_cache_misses: int = 0


current_telemetry: ContextVar[RequestTelemetry | None] = ContextVar(
    "request_telemetry", default=None
)


def increment(name: str) -> None:
    stats = current_telemetry.get()
    if stats is not None:
        setattr(stats, name, getattr(stats, name) + 1)


def instrument_database(engine) -> None:
    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def before_query(conn, cursor, statement, params, context, executemany):
        stats = current_telemetry.get()
        if stats is not None:
            stats.db_count += 1
            context.openscout_start = perf_counter()

    @event.listens_for(engine.sync_engine, "after_cursor_execute")
    def after_query(conn, cursor, statement, params, context, executemany):
        stats = current_telemetry.get()
        started = getattr(context, "openscout_start", None)
        if stats is not None and started is not None:
            stats.db_ms += (perf_counter() - started) * 1000
