# OpenScout AI

OpenScout ingests GitHub issues into PostgreSQL through seed ingestion, demand-driven search, and incremental repository sync. The Day 3 embedding worker runs independently of those paths and the FastAPI requests.

## Issue embeddings

The worker embeds open, unassigned issues using [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2). This compact model supports local CPU inference and produces 384-dimensional vectors. The worker loads it on first use, puts the title before the body, normalizes whitespace, and truncates by word-piece count within the 256-token budget, including special tokens. The original issue text stays in PostgreSQL.

The existing ingestion upsert computes a SHA-256 hash of the title and body. The worker repairs missing or invalid hashes on selected older rows. It skips embeddings whose stored hash and model identity match the current values. The identity includes the model name, pinned revision, and preprocessing version. Changes to comments or sync timestamps leave matching vectors valid. Closed or assigned issues are excluded.

Each batch reads its source rows, closes the database transaction, runs inference, then commits successful writes. Writes recheck that the issue is still open and unassigned and its text and hash still match. A failed item or a result discarded after a concurrent edit can be retried on the next run. When consuming vectors, filter by the current model identity and content hash.

### Configuration and database setup

Configure `DATABASE_URL` in `.env` for your PostgreSQL instance. The existing Compose service uses `pgvector/pgvector:pg17`. The additive migration enables the `vector` extension and adds nullable embedding fields to `github_issues`. The database role needs permission to enable the extension unless it has already been enabled.

```sh
uv sync --locked
docker compose up -d postgres
uv run alembic upgrade head
```

| Setting | Default |
| --- | --- |
| `EMBEDDING_MODEL` | `sentence-transformers/all-MiniLM-L6-v2` |
| `EMBEDDING_MODEL_REVISION` | `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` |
| `EMBEDDING_DEVICE` | `cpu` |
| `EMBEDDING_INFERENCE_BATCH_SIZE` | `32` |
| `EMBEDDING_DB_BATCH_SIZE` | `100` |

The schema requires 384 dimensions. If you change models, provide a matching immutable revision and a compatible tokenizer. The first real embedding run downloads the model weights to the Hugging Face cache. Keep workers on the same model identity. Windows and Linux use the CPU Torch index by default. GPU devices require a compatible PyTorch installation.

### Run the worker

```sh
uv run python -m scripts.embed_issues --dry-run
uv run python -m scripts.embed_issues --batch-size 5 --max-issues 5
uv run python -m scripts.embed_issues
```

Without `--max-issues`, the worker walks all pending batches. The limit counts issues attempted, including failures. The dry run only reports the pending count within the limit. The worker logs selected, generated, stored, reused, discarded, and failed counts with elapsed and average times. It exits nonzero on processing errors. You can rerun it after fixing an error. Already valid embeddings are reused. `GET /api/issues/stats` reports aggregate coverage and embedding metadata.

### Testing

```sh
uv run python -m pytest -q
```

Set `TEST_DATABASE_URL` to an asyncpg PostgreSQL URL with pgvector enabled and permission to create a temporary schema. Run `uv run python -m pytest -q tests/test_embedding_postgres.py` for vector storage, invalidation, concurrent updates, retry behavior, and a cosine-distance smoke query. Set `RUN_REAL_EMBEDDING_TEST=1` and run `uv run python -m pytest -q tests/test_embeddings.py` to test the pinned model with sample issue text.

### Limitations

Each issue has one vector. Long issue bodies are truncated and the initial model is primarily English. The standalone CPU worker handles bulk generation and retries.

## Semantic and hybrid retrieval

Apply the search migration with `uv run alembic upgrade head`. Start the app with `uv run uvicorn app.main:app --reload` and open `/docs` to call `POST /api/search/retrieve`. The existing `POST /api/search/issues` endpoint still handles GitHub issue search.

Example body for `POST /api/search/retrieve`:

```json
{
  "query": "improve async database connection recovery",
  "mode": "hybrid",
  "language": "Python",
  "required_labels": ["help wanted"],
  "excluded_labels": ["wontfix"],
  "min_stars": 100,
  "limit": 10,
  "allow_github_discovery": true,
  "discovery_keywords": ["asyncpg", "connection"]
}
```

- **Semantic** embeds the query with the same pinned model as the issue worker. PostgreSQL sorts valid vectors by cosine distance. The response reports `1 - distance` as similarity.
- **Keyword** uses PostgreSQL's `simple` configuration, a stored generated `tsvector`, and a GIN index. Titles carry more weight than descriptions. The database binds the query as a parameter to `websearch_to_tsquery` and scores matches with `ts_rank_cd`. This mode runs without model inference and can retrieve issues whose embeddings are missing or stale. [PostgreSQL text search documentation](https://www.postgresql.org/docs/17/textsearch-controls.html)
- **Hybrid** fuses the two ranked lists with reciprocal rank fusion. Each list contributes `1 / (k + rank)` starting at rank 1, with `k = 60` by default. The API preserves component scores and sorts equal fused scores by issue ID. RRF scores express rank agreement and have no probability interpretation.

Every mode filters to known open, unassigned issues. Repository and language names are compared case-insensitively. Labels use exact matches. Use `repository` with an `owner/name` value to narrow a search. The response includes issue and repository metadata, synchronization timestamps, scores, and retrieval diagnostics. Returned issues update their access timestamps for retention.

### Coverage and GitHub discovery

Coverage requires at least the smaller of the requested limit and the configured minimum to have been synced within the freshness window. Semantic and hybrid searches also require the configured fraction of that target to have usable cosine similarity above the coverage threshold. Missing or stale embeddings cannot count toward that fraction. The thresholds are experimental.

Discovery is opt-in per request. When local coverage falls short, the service makes at most one bounded discovery pass using either explicitly supplied keywords or up to five sanitized query terms. Fixed qualifiers restrict the search to public, open, unassigned issues. The same metadata filters used for local results apply to discovered results. Matching rows use the existing search cache and ingestion upserts, and the worker tries a bounded batch of their outstanding embeddings before local retrieval runs again. Rate limiting, timeouts, and incomplete embedding batches can return available results with `partial` and a diagnostic reason. A cached discovery can satisfy the pass. Results reflect known repository state and can change on GitHub between synchronizations.

### HNSW

The migration adds a cosine HNSW index for non-null vectors. Exact retrieval is the default. When HNSW is enabled, PostgreSQL chooses the plan and can still favor an exact scan. Metadata filters and invalid embeddings can shrink approximate results because they are evaluated during the scan. The service falls back to exact retrieval when the approximate result set is short. On pgvector 0.8 and later, strict iterative scans can visit more of the index, subject to the configured scan budget. Indexing trades disk space and write work for faster candidate lookup on suitable corpora. [pgvector indexing and filtering](https://github.com/pgvector/pgvector)

### Configuration

| Environment variable | Default | Purpose |
| --- | ---: | --- |
| `RETRIEVAL_DEFAULT_LIMIT` / `RETRIEVAL_MAX_LIMIT` | 20 / 50 | Returned result limits |
| `RETRIEVAL_VECTOR_CANDIDATES` / `RETRIEVAL_KEYWORD_CANDIDATES` | 100 / 100 | Maximum candidates from each ranker |
| `RETRIEVAL_RRF_K` | 60 | Rank fusion constant |
| `RETRIEVAL_MIN_SIMILARITY` | 0.35 | Semantic candidate cutoff |
| `RETRIEVAL_MIN_LOCAL_CANDIDATES` | 10 | Fresh result target, capped by the request limit |
| `RETRIEVAL_FRESH_HOURS` | 72 | Local coverage freshness window |
| `RETRIEVAL_COVERAGE_SIMILARITY` / `RETRIEVAL_MIN_VECTOR_FRACTION` | 0.40 / 0.50 | Semantic coverage threshold and required fraction |
| `RETRIEVAL_GITHUB_ENABLED` | true | Server-wide discovery switch |
| `RETRIEVAL_DISCOVERY_LIMIT` / `RETRIEVAL_DISCOVERY_ATTEMPTS` | 100 / 1 | Maximum GitHub candidates and passes (0 disables passes) |
| `RETRIEVAL_DISCOVERY_EMBED_LIMIT` | 10 | Maximum outstanding discovered embeddings to attempt |
| `RETRIEVAL_TIMEOUT_SECONDS` | 20 | Search budget |
| `EMBEDDING_CONCURRENCY` | 1 | Simultaneous model jobs per process |
| `RETRIEVAL_HNSW_ENABLED` | false | Permit approximate vector retrieval |
| `RETRIEVAL_HNSW_EF_SEARCH` | 120 | Initial HNSW search breadth |
| `RETRIEVAL_HNSW_ITERATIVE` / `RETRIEVAL_HNSW_MAX_SCAN_TUPLES` | true / 20000 | Iterative scans and tuple budget |

### Evaluation

Run `uv run python -m scripts.evaluate_retrieval` against a migrated PostgreSQL database with permission to create a temporary schema. It uses the checked-in set of 28 synthetic issues and 26 hand-labeled searches, the pinned model, and pgvector. The script reports macro-averaged ranking metrics. Recall@20 uses the labeled fixture pool and excludes queries with no relevant labels. It cannot estimate global GitHub recall. Latencies include warm query inference for vector modes, database ranking, and fusion where applicable. They exclude HTTP serving, result hydration, access tracking, and GitHub network time. The fallback rate counts policy decisions with discovery allowed. The evaluation sends no requests to GitHub.

Measured with pgvector 0.8.7 and the pinned CPU model:

| Method | Precision@10 | Recall@20 | MRR | NDCG@10 | Median / p95 | Filter violations |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Keyword | 0.054 | 0.396 | 0.385 | 0.371 | 7.34 / 17.27 ms | 0 |
| Exact semantic | 0.104 | 0.860 | 0.846 | 0.803 | 21.82 / 64.34 ms | 0 |
| HNSW semantic | 0.104 | 0.860 | 0.846 | 0.803 | 35.37 / 84.65 ms | 0 |
| Hybrid, exact vectors and RRF | 0.115 | 0.923 | 0.904 | 0.852 | 29.19 / 81.25 ms | 0 |

HNSW recovered 100% of exact top-ten neighbors across the 23 queries with exact matches. `EXPLAIN ANALYZE` confirmed the index in the isolated HNSW run. The default planner chose the issue-state index and exact sorting for the fixture probe. The default coverage policy classified 0 of 26 queries as sufficient for each method, so all 26 qualified for fallback with discovery allowed. This small fixture has few candidates per subject and uses the production target of ten fresh local results for a limit of twenty.

Two repository-filtered probes on the backfilled local corpus recovered 4 of 11 exact neighbors at `ef_search=8` with iterative scans off, 10 of 11 with strict iterative scans on, and 11 of 11 with strict iterative scans and `ef_search=120`. The default planner still used a sequential scan for a broad probe on the local corpus.

Known limitations include lossy tokenization of punctuation-heavy terms such as `C++`, `C#`, and some code identifiers. Use the structured language filter when language is a hard requirement. Long natural-language questions can produce overly strict keyword matches. The small fixture is useful for repeatable regressions, while live relevance and ANN recall depend on the repository mix and filters.
