# Day 9 implementation status

Day 9 adds the Next.js workspace and the configurations for a private FastAPI backend and PostgreSQL-backed demo on Render. This report records repository implementation. Release validation and hosting are pending.

## Frontend routes

| Route | Behavior |
| --- | --- |
| `/` | Public introduction, illustrative recommendation, and privacy summary |
| `/login`, `/register` | GitHub sign-in and registration through first successful sign-in |
| `/chat`, `/chat/[conversationId]` | Authenticated chat, paginated history, saved recommendation cards, rename, archive, and delete |
| `/discover` | Catalog browse and bounded keyword, semantic, and hybrid search |
| `/profile` | Versioned updates to skills, goals, requirements, and exclusions |
| `/settings` | Stored memory, individual removals, data deletion, and logout |
| `/feedback`, `/bookmarks` | Review recommendation feedback and saved opportunities |

## FastAPI integration

| API | Contract used by the frontend |
| --- | --- |
| `/api/auth/github`, `/api/auth/me`, `/api/auth/session`, `/api/auth/account` | Exchange GitHub OAuth credentials, read verified identity, revoke a session, or delete the account |
| `/api/profile`, `/api/profile/preferences` | Read preferences, patch changed fields using `profile_version`, remove stored preferences |
| `/api/conversations`, `/api/conversations/{id}`, `/api/conversations/{id}/messages` | Manage conversations and page messages with their saved assistant recommendations |
| `/api/agent/chat`, `/api/recommendations` | Submit a chat with an idempotency key or request structured personalized recommendations |
| `/api/issues`, `/api/search/retrieve` | Read filtered catalog issues or retrieve a bounded result set |
| `/api/feedback`, `/api/feedback/{id}` | List, filter, add, edit, or delete feedback using the issued recommendation item identifier |

## Data and changes

- `frontend/src/app`, `frontend/src/components`, `frontend/src/lib`, and `frontend/tests` add routes, views, the API proxy and typed client, server session handling, and availability component tests.
- `app/api/routes`, `app/api/boundary.py`, `app/main.py`, `app/config.py`, `app/database`, and `app/schemas` add GitHub identity, readiness probes, request controls, and the workspace API extensions.
- `migrations/versions/a4de29018bc1_add_github_oauth_identity.py` adds a unique nullable GitHub account ID to `users`. It follows the Day 8 migration `ca927ff50e10`. Existing local accounts have no GitHub identity until separately provisioned through OAuth.
- The existing schema stores catalog issues and embeddings in PostgreSQL with pgvector. Users own profiles, sessions, conversations, recommendation runs, and feedback. Messages are linked to chat receipts, which hold replayable assistant responses. Recommendation runs contain items with issue snapshots and availability metadata.
- `Dockerfile`, `frontend/Dockerfile`, `docker-compose.yml`, `render.yaml`, and the environment examples define local and hosted services. `scripts/maintenance.py` coordinates seeding, sync, embeddings, and cleanup. `.github/workflows/backend.yml` configures both backend and frontend CI jobs.

## Release evidence

| Item | Status |
| --- | --- |
| Day 9 migration | Authored. Application to a database is pending. |
| Tests and builds | Backend tests, frontend checks, and Docker builds are pending. |
| Historical evaluation | Day 8 recorded 12 of 12 expected availability outcomes and zero false verifications in fixtures. The live reranker sample personalized two of three queries under simulated GitHub availability. See [Day 8 results](day8-report.md) and [the earlier readiness audit](backend-readiness.md). |
| Deployment and live URLs | Blueprint prepared. No cloud resources provisioned or live URL recorded. |
| Production seed and smoke test | Pending hosted deployment, migrations, and isolated test credentials. |
| Infrastructure sizing | Initial allocations and estimated costs are in the [deployment guide](deployment.md). Image size, startup time, and memory usage remain unmeasured on Render. |
| Demo media | The [demo script](demo.md) is ready. Screenshots and recording are pending a running workspace. |

## Known limitations and release blockers

- OAuth and production provider credentials, an invite list, and the confirmed frontend hostname are needed for the hosted demo.
- The chat API completes synchronously. Written responses show a pending state until the result arrives.
- GitHub availability is a point-in-time observation. Cached checks display their timestamp, and a match score represents relevance.
- Semantic search depends on the embedded catalog's coverage. The curated dataset and the Day 8 fixtures cover a small set of repositories and queries.
- Measure resource use and validate the migration, request budgets, provider behavior, security boundaries, and complete hosted workflow before opening the demo. A public rollout or multiple replicas would also benefit from shared admission controls and a larger independently judged evaluation.
