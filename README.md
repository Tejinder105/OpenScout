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

## Day 5 — Tool-calling agent

`POST /api/agent/chat` takes a developer request and returns a structured response with
`status`, `message`, extracted `preferences`, `candidate_ids`, database-resolved
`candidates`, `clarification_question`, `partial`, `warnings`, `request_id`, and
`processing_ms`. Anonymous calls keep preferences and conversation context request-scoped.
Valid statuses are `results`, `clarification`, `no_results`, `partial`, and `error`.
Provider failures return HTTP 503 with the same response shape. Existing issue and
retrieval endpoints keep their previous request and response formats.

### Configuration

Run `uv sync --locked` and set `OPENROUTER_API_KEY` in the environment or local `.env`.
OpenScout uses the asynchronous OpenAI SDK against OpenRouter's Responses API. The
default model's OpenAI and Azure endpoints advertise native tools and structured
outputs. Routing uses `require_parameters: true`. If you change the model, check its
provider capabilities and run the opt-in smoke test.
[Default model capabilities](https://openrouter.ai/openai/gpt-4.1-mini/providers) ·
[Responses API](https://openrouter.ai/docs/api/api-reference/responses/create-a-response) ·
[Provider routing](https://openrouter.ai/docs/guides/routing/provider-selection)

| Setting | Default | Use |
| --- | --- | --- |
| `OPENROUTER_API_KEY` | Empty | Provider credential |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | OpenAI-compatible endpoint |
| `AGENT_MODEL` | `openai/gpt-4.1-mini` | Model for extraction and agent turns |
| `AGENT_MAX_STEPS` | 5 | Agent rounds after preference extraction |
| `AGENT_MAX_TOOL_CALLS` | 8 | Proposed calls processed, including duplicates and rejected calls |
| `AGENT_MAX_SEARCH_CALLS` | 2 | Distinct search executions |
| `AGENT_TIMEOUT_SECONDS` | 60 | Overall request budget |
| `AGENT_MAX_OUTPUT_TOKENS` | 2000 | Output tokens per model response |
| `AGENT_TOOL_RESULT_LIMIT` | 10 | Tool candidate and profile repository sample cap |
| `AGENT_MAX_GITHUB_REQUESTS` | 24 | Outbound GitHub HTTP attempts per request, including retries |
| `AGENT_TOOL_OUTPUT_CHARS` | 12000 | Serialized JSON character cap per tool response |

The agent route accepts up to 64 KiB, 2,000 characters per message, and up to
eight prior user or assistant messages. All message text together is capped at
8,000 characters. Search uses the Day 4 timeout plus one second for response
compaction. Other tools have a 12-second timeout. The SDK allows one transient
retry and preference extraction allows one corrective retry.

### Preferences and execution

`DeveloperPreferences` separates skills the developer already has from desired
contribution skills. It also captures languages, frameworks and tools, interests,
experience, contribution types, difficulty, preferred repositories, and additional
preferences. Unspecified fields use empty lists or null. The nested
`hard_requirements` record holds required or excluded repository names, languages
and labels, minimum stars, and conditions or exclusions that require semantic judgment.

The first model request extracts preferences using a strict JSON schema. The agent
then uses native client function calls to choose tools. The backend validates arguments,
executes calls sequentially, and returns JSON results with the original call IDs.
It resends the required response items with the request-scoped conversation. Successful
calls can be reused within the request. The database resolves the final issue IDs and
rechecks their hard metadata requirements and known open, unassigned status.

| Tool | Inputs and behavior |
| --- | --- |
| `search_issues` | Natural-language query, retrieval mode, language, repository, labels, minimum stars and limit. Uses Day 4 local-first search with bounded GitHub discovery. |
| `get_issue_details` | GitHub issue database ID and optional status refresh. Returns stored title, description excerpt, labels, and status. |
| `get_github_profile` | GitHub username supplied by the developer and optional public repository sample size. Observed languages indicate possible familiarity. |
| `get_repository_details` | Public `owner/name` or repository database ID and optional refresh. Returns repository metadata and its source. |
| `verify_issue_availability` | GitHub issue database ID. Checks the live state and assignment and timestamps the check. |

```bash
curl -X POST http://localhost:8000/api/agent/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"Find FastAPI documentation issues in Python repositories only."}'
```

```json
{
  "message": "Find async issues like the ones we discussed, using Python repositories only.",
  "github_username": "octocat",
  "conversation": [
    {"role": "user", "content": "I'm interested in database drivers."}
  ]
}
```

### Security and limitations

Only the five registered handlers can run. Issue IDs used for direct lookups must
appear in developer messages or prior tool results. External descriptions and labels
are bounded, untrusted data. The API builds candidate metadata and the result summary
from backend evidence. Stored and live availability are explicitly distinguished.
GitHub discovery failures can produce partial results from the available local data.
If a hard semantic exclusion cannot be verified from available metadata, the API
withholds candidates and explains the limitation. Natural-language extraction remains
model-dependent. Repository-local issue numbers and issue URLs have no direct lookup
tool. Use a GitHub issue database ID for issue-specific lookups.

Structured logs record request ID, configured model, model calls, token counts when
reported, tool names and durations, search fallbacks, GitHub request count, validation
failures, latency, and final status. Cost is omitted when reliable charge data is
unavailable. Logs exclude request text, credentials, tool payloads, profile records,
and model reasoning.

### Evaluation and tests

`evaluations/agent_cases.json` contains 18 scenarios. The deterministic tests replay
model turns and assert outcomes, extracted preferences, tool-call pairing, candidate
grounding, and enforcement against malformed and injected inputs. This measures
execution behavior under controlled inputs. The PostgreSQL suite also exercises the
FastAPI route with actual retrieval and final candidate revalidation in a temporary
schema.

Run `uv run pytest -q`. Set `TEST_DATABASE_URL` to a PostgreSQL database with pgvector
and test-schema creation permission to enable database integration coverage. To
exercise the configured provider and a native profile tool, set `RUN_REAL_AGENT_TEST=1`
and run `uv run pytest -q tests/test_agent_provider_live.py`. For a broader, optional
real-model evaluation, run `uv run python -m scripts.evaluate_agent` with provider and
database credentials. It reports tool selection, schema-valid arguments, preference
matches, constraint violations, grounded IDs, task completion, latency and token usage.
Cases that require synthetic records or malformed provider output run only in the
deterministic suite. Live rules allow different tool orders and account for differences
in the issue corpus. Live evaluation sends model requests and may perform normal GitHub
discovery.

The Day 5 verification run passed 83 tests with PostgreSQL integration enabled,
including all 18 scripted agent scenarios. The opt-in OpenRouter smoke test and live
evaluation require `OPENROUTER_API_KEY`. A separate live GitHub check verified the
public profile, repository sample, and repository lookup by name and ID. The existing
embedding smoke test passed separately using the pinned Sentence Transformers model.

## Day 6 — Conversational memory

Apply `uv run alembic upgrade head`. Migration `2f0ca67d49bd` adds memory and account
tables to the existing PostgreSQL database. One user owns one developer profile and
can own multiple conversations. Each conversation has ordered messages and a summary
watermark. Preference history records field operations and links to the developer
message that authorized a chat-based update. A chat receipt binds an idempotency key
to one turn and its response.

### Authentication and endpoints

Create an MVP account through `POST /api/auth/sessions`. Save the returned
`access_token` and send it as `Authorization: Bearer <token>` on authenticated
requests. PostgreSQL stores the token's SHA-256 digest and a 30-day expiration.
`DELETE /api/auth/session` revokes the current token. A GitHub username is public
profile context. The bearer token establishes identity. Token recovery and
GitHub ownership verification require a future account flow.

| Method | Endpoint | Use |
| --- | --- | --- |
| POST | `/api/auth/sessions` | Create an account with optional `github_username` and `display_name`; receive the bearer token. |
| DELETE | `/api/auth/session` | Revoke the presented token. |
| GET | `/api/profile` | Inspect the current profile and `profile_version`. |
| PATCH | `/api/profile` | Apply explicit operations using the current `profile_version`. |
| GET | `/api/profile/history` | Page through preference changes with `before_id` and `limit`. |
| DELETE | `/api/profile/preferences` | Clear all preferences, or one `field`, using the current `profile_version` query parameter. |
| POST | `/api/conversations` | Start a conversation with an optional title. |
| GET | `/api/conversations` | List conversations using `limit`, `offset`, and the `archived` filter. |
| GET | `/api/conversations/{id}` | Read a conversation you own. |
| GET | `/api/conversations/{id}/messages` | Read user and assistant messages using `after_sequence` and `limit`. |
| PATCH | `/api/conversations/{id}` | Rename, archive, or restore a conversation. |
| DELETE | `/api/conversations/{id}` | Delete the conversation and its messages. |
| POST | `/api/agent/chat` | Continue the supplied `conversation_id`, or create one when omitted. |

Authenticated chat loads conversation history from PostgreSQL. Anonymous Day 5 chat
continues to accept request-scoped history and cannot access saved profiles or
conversations. An authenticated client can send a new `Idempotency-Key` per turn
and reuse it with the identical body after a transport retry. The API replays a
completed response. It returns HTTP 409 for an active turn, a changed body using
the same key, or a profile-version conflict. After a conflict, use a new key for a
new turn. Chat returns `conversation_id`, `message`, `candidates`,
`profile_version`, `preference_updates`, `status`, and `partial`, along with
the Day 5 response fields.

### Example

Send these bodies to `POST /api/agent/chat` with the same bearer token and a distinct
idempotency key for each turn.

1. `{"message":"I know Python. I want to learn Rust. From now on, only recommend Python projects."}`
2. `{"conversation_id":"<returned UUID>","message":"Make them beginner-friendly for this search."}`
3. `{"message":"Find me something new."}`

The third request opens a new conversation. It still uses the saved Python
requirement and Rust learning goal. An explicit instruction such as
“Forget my Python language requirement” can remove the saved filter. An explicit
confirmation such as “Yes, save that” may promote the immediately previous developer
request. Inspect or change preferences directly with a versioned profile patch.

```json
{
  "profile_version": 2,
  "updates": [
    {"field": "skills", "operation": "ADD", "value": ["Go"]},
    {"field": "preferred_difficulty", "operation": "REPLACE", "value": "beginner"}
  ]
}
```

### How memory affects the agent

The backend persists the incoming user message before it calls the model. The model
proposes field-level operations with supporting developer-message excerpts. Python
checks the evidence and applies `ADD`, `REMOVE`, `REPLACE`, `CLEAR`, or
`NO_CHANGE`. Case-insensitive comparison deduplicates entries while retaining their
stored spelling. Skills and learning goals are separate. Omitted fields remain
unchanged, and temporary constraints are combined with saved restrictions for the
current search. Conflicting requirements that need clarification leave the profile
unchanged.

The agent retrieves recent messages from the active conversation and adds the current
profile and any eligible summary. The estimated context budget preserves the latest
message, instructions, tools and hard requirements. Older history is dropped first,
and tool results may be shortened to fit continuation rounds. Older messages can
be summarized in batches. Summaries include a watermark and provide historical
context only. If summarization fails, the agent continues with recent messages.

The new `get_user_preferences` tool reads the authenticated profile.
`update_user_preferences` validates operations against the changes already authorized
by the developer's message and returns the staged profile version. Tool arguments
contain no user selector. The backend commits the final profile and history changes
with the assistant message after successful generation, using optimistic version
checks. No database transaction remains open during model calls.

Search still uses Day 4 retrieval. Saved repository, language, label, and star
restrictions are enforced through metadata filters and checked again when returning
candidates. Broader searches can use saved interests and learning goals. Unverifiable
semantic exclusions are disclosed and candidates are withheld.

### Configuration

| Setting | Default |
| --- | ---: |
| `MEMORY_ENABLED` | true |
| `MEMORY_RECENT_MESSAGES_LIMIT` | 12 |
| `MEMORY_MAX_CONTEXT_TOKENS` | 4000 |
| `MEMORY_SUMMARY_ENABLED` | true |
| `MEMORY_SUMMARY_TRIGGER_MESSAGES` | 20 |
| `MEMORY_MAX_SUMMARY_TOKENS` | 500 |
| `MEMORY_MAX_PREFERENCES_PER_FIELD` | 30 |
| `MEMORY_UPDATE_MAX_RETRIES` | 1 |
| `MEMORY_MESSAGE_MAX_LENGTH` | 8000 |

Token budgeting is an application estimate because OpenRouter can route to providers
with different tokenizers. `MEMORY_UPDATE_MAX_RETRIES` limits corrective attempts for
invalid memory extraction. Profile version conflicts return HTTP 409 so the client
can reload the latest version. PostgreSQL preserves original messages until the
conversation is deleted.

### Privacy and deletion

User and assistant messages are separate from operational tool traces. Recognizable
credentials are redacted before persistence and model use. GitHub content and
assistant messages cannot authorize preference writes. Memory logs contain request
IDs, status, latency, estimated context size, and update counts.

Deleting a conversation removes its messages and summaries while preserving saved
profile preferences. Clearing a stored preference redacts its audit values, invalidates
derived summaries and earlier chat replays, and excludes older messages from future
model context. Those originals remain available in the authenticated conversation
history until that conversation is explicitly deleted.

### Verification

Run `uv run python -m scripts.evaluate_memory` for deterministic memory comparisons.
The 24 scenarios include recall, changes, temporary filters, contradictory requirements,
user isolation, summaries, and prompt injection. The comparison replays the same
structured proposals with conversation-scoped state as the Day 5 reference and
durable profiles for Day 6. It measures backend behavior with scripted extraction.
It does not represent live model extraction accuracy, provider latency, or tokenizer
usage reported by OpenRouter.

The deterministic run covered 60 turns. Day 6 recalled 28 of 28 expected field
values, compared with 12 of 28 for the request-scoped reference. All 66 state checks
passed, and rejected proposals produced zero writes. Peak estimated extraction
context was 624 tokens and median local processing per scripted turn was 0.18 ms.

Run `uv run pytest -q` for the regression suite. Set `TEST_DATABASE_URL` to a
PostgreSQL database with pgvector and test-schema creation permission for integration
coverage. Those tests exercise ownership, credential hashing, message ordering,
concurrent updates, rollback, idempotency, deletion, and saved hard constraints
against the real retrieval pipeline. Live authenticated LLM testing requires
`OPENROUTER_API_KEY`.

The full verification run passed 117 tests, including PostgreSQL integration and
the pinned embedding smoke test. The live OpenRouter test was skipped because a
key was unavailable. Alembic reported no schema drift after the local migration.
