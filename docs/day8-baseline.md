# Day 8 baseline audit

The local Day 7 workspace builds on commit `7d45d60` and contains uncommitted
Day 7 code. Baseline tests ran before Day 8 application changes against an
isolated PostgreSQL 17 and pgvector container. Alembic upgraded from an empty
database to `be701f4c230a`.

| Check | Baseline |
| --- | --- |
| Regression suite | 162 passed in 15.42 s, 3 opt-in tests skipped |
| Ruff lint and formatting | Passed across 73 Python files |
| Secrets | No tracked `.env` or common credential-pattern match in HEAD |
| Existing Day 7 fixture | 28 issues, 3 profiles, keyword 58 ms, hybrid 86 ms, live reranking 16.54 s mean |
| Live verification fixture | Simulated availability. Day 7 separately exercised one public GitHub issue lookup |

The API already separates token ownership from model tool arguments. SQL search
values are bound. Profiles use optimistic versions and per-user locking.
Recommendation retrieval reuses SQL, embeddings, discovery caches, and a shared
GitHub budget. Reranking validates evidence and falls back to retrieval order.
Verification caches issue content and uses conditional requests. The existing
live profile lookup has shown external timeouts.

Missing capabilities included recommendation exposure records, feedback ownership
and retention, consistent HTTP error envelopes, public request rate limits,
and a unified offline report. The test directory was excluded by the repository
ignore rules apart from two Day 7 files. The existing evaluation tools used
different report shapes and mixed fixture and live runs. Retrieval normally
performed separate SQL retrieval passes before and after successful query
embedding. Sequential GitHub checks and model inference remain separately
measured costs. The baseline credential scan is scoped to the tracked HEAD
and common token patterns.
