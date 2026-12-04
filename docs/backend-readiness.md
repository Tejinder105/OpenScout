# Backend readiness for frontend integration

This audit describes the backend before the Day 9 workspace changes. See [the Day 9 implementation status](day9-implementation.md) for current routes and pending release checks.

## API contract

FastAPI serves OpenAPI 3.1 at `/openapi.json`. The audit inspected the generated
schema and exercised the routes against a disposable pgvector database.

| Surface | Verified behavior and integration notes |
| --- | --- |
| Accounts | `POST /api/auth/sessions` provisions a new local account and returns a 30-day bearer token. A supplied GitHub username is a profile hint. The API currently has no GitHub OAuth, sign-in recovery, or token refresh. |
| Profile | Authenticated reads and preference history are scoped to the account. Updates use `profile_version` for optimistic concurrency. |
| Conversations | Create, list, read, edit, archive, delete, and message pagination require authentication. Other users' conversation IDs are denied. |
| Chat | Anonymous chat is available. Persistent conversations and idempotency keys require a bearer session. OpenAPI advertises both modes and the two response bodies used for HTTP 503. |
| Recommendations | The route requires authentication. The response carries stable run and item identifiers, per-item verification source and timestamp, and partial-result metadata. Hybrid fallback has no personalized score or explanation. |
| Feedback | The API takes an issued recommendation item ID. It enforces ownership on create, read, edit, and delete. Duplicate engagement submissions reuse the existing row. |

Authenticated responses carry `Cache-Control: no-store`. The API uses
`X-Request-ID` and a structured error object. Use a same-origin frontend API
proxy for integration. This repository has no frontend or cross-origin
configuration yet.

## Security and resource controls

- Fresh GitHub checks require explicit lock and assignee fields and positive
  public repository evidence. The issue endpoint can omit repository metadata.
  The client looks up the repository in that case and reuses the lookup
  within the request, including when issue ETags return a 304.
  [GitHub issue endpoint](https://docs.github.com/en/rest/issues/issues#get-an-issue)
- When verification, discovery, or synchronization confirms a repository is
  private, its catalog entries become ineligible for public issue reads and
  retrieval. The verifier discards private issue payloads. Verification
  snapshots created before the stricter policy are refreshed once.
- Default HTTP admission allows 60 expensive requests per peer per minute and
  32 in flight per worker. Public issue reads share the admission budget. The
  limiter stays active under an ASGI mount prefix. Rejection returns HTTP 429
  and `Retry-After`.
- OpenRouter and Gemini share a 12-attempt provider budget for each HTTP
  request. The recommendation reranker also has a two-call limit. Chat and
  recommendations share a 24-attempt GitHub budget within each request.
  Standalone retrieval and search allow 64 GitHub attempts. Retries and
  repository checks count against these limits, so additional repository
  confirmation can lead to fewer results under the same budget.

## Day 8 evidence and limitations

Day 8's controlled run found 12 out of 12 correct availability outcomes,
zero false verifications, and 58 grounded explanations. On the five held-out
profiles, judged NDCG@10 was 0.726 for hybrid retrieval with profile context and
0.609 for scripted reranking. The separate live reranker personalized two of
three requests. These are small fixture measurements. They do not establish
production quality, capacity, or the latency of the added repository checks.
[Day 8 evaluation](day8-report.md)

## Before public deployment

- Build and validate the application image and cloud configuration. The current
  Compose file supplies the database. Apply migrations on the target database
  and obtain a green hosted CI run for the release revision.
- Configure TLS, a same-origin API proxy or a deliberately scoped CORS policy,
  and trusted proxy forwarding. Add a shared edge quota before scaling to
  multiple workers or replicas. Verify timeouts and pool behavior on the
  deployment topology.
- Use a GitHub credential limited to the intended public catalog. Confirm live
  provider credentials, quotas, and failure handling. If recoverable identity
  is part of the release, implement that flow before offering a sign-in UI.

## Verification runs

- Baseline on Day 8 commit `2f30b79` passed 168 tests. Three opt-in tests
  were skipped in that initial run.
- The final PostgreSQL suite passed 176 tests with the pinned embedding smoke
  enabled. The two network opt-ins, Gemini agent and OpenRouter reranker, passed
  in a separate run.
- Alembic has one head, `ca927ff50e10`. Clean upgrade and Day 7 to Day 8
  downgrade and re-upgrade passed locally. The existing account fixture
  survived the rollback and re-upgrade. The readiness fixes add no migration.
- Ruff lint, Ruff formatting, and the diff whitespace checks passed.
- The final runtime rerun passed all 10 end-to-end assertions, including
  chat idempotency, and all 12 simulated availability cases with zero false
  verifications. The separate live GitHub probe used two requests and
  correctly identified a closed public issue.
