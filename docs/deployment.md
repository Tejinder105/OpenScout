# Deploying OpenScout

## Local Docker Compose

1. Copy the root `.env.example` to `.env`. Add `GITHUB_TOKEN` for public issue data. Set `AGENT_PROVIDER` and its corresponding API key for chat, and configure `OPENROUTER_API_KEY` for personalized ranking.
2. Run `docker compose up --build` from the repository root. The migration container waits for PostgreSQL, and FastAPI starts after the migration succeeds.
3. Open [the local application](http://localhost:3000). Use that hostname consistently with `APP_ORIGIN`. The API and PostgreSQL host ports are bound to loopback.
4. To populate an empty local catalog, run `docker compose exec backend python -m scripts.maintenance seed --apply`. It ingests one page from each of four curated repositories and attempts up to 100 embeddings. Subsequent jobs process the remaining eligible rows.

The Compose project keeps its existing `postgres_data` volume. If the volume was initialized previously, use its original database credentials. The example password works with a new local volume.

## Local development without the application containers

Start PostgreSQL using `docker compose up -d postgres`. With Python 3.12 and uv installed, run the backend from the repository root.

```sh
uv sync --locked
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

In a second terminal, use Node.js 22 and start the frontend. Copy `frontend/.env.example` to `frontend/.env.local` first.

```sh
cd frontend
npm ci
npm run dev
```

| Setting | Where | Purpose |
| --- | --- | --- |
| `DATABASE_URL`, `DATABASE_POOL_SIZE`, `DATABASE_MAX_OVERFLOW` | Backend and database jobs | PostgreSQL connection and limits |
| `GITHUB_TOKEN` | Backend and maintenance | Public catalog retrieval, verification, and sync |
| `GITHUB_OAUTH_CLIENT_SECRET`, `GITHUB_OAUTH_CALLBACK_URL`, `GITHUB_OAUTH_ALLOWED_IDS` | Backend | GitHub credential, exact callback URL, and numeric invite list |
| `GITHUB_OAUTH_CLIENT_ID` | Backend and Next.js server | OAuth application identifier |
| `AGENT_PROVIDER`, `AGENT_MODEL`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY` | Backend | Agent model and provider credentials |
| `RERANK_MODEL`, `EMBEDDING_MODEL_REVISION` | Backend | Reranker and immutable embedding model revision |
| `APP_ORIGIN` | Next.js server | Exact browser origin for OAuth and CSRF checks |
| `BACKEND_API_URL` or `BACKEND_SERVICE` | Next.js server | Private API origin or Render private host and port |
| `DEV_SESSION_ENABLED`, `DEV_SESSION_CREATION_ENABLED`, `ANONYMOUS_AGENT_ENABLED` | Next.js for the first flag, backend for the other two | Local development switches, disabled by the deployment blueprint |
| `CATALOG_AUTH_REQUIRED` | Backend | Require a valid session for issue reads and retrieval in the hosted demo |

## Render

The [Blueprint](../render.yaml) defines a public Next.js service, private FastAPI service, private PostgreSQL 17 database, and a scheduled job in the same region. The database supports pgvector and migrations run through the backend pre-deploy command. Render terminates HTTPS at the frontend. Browser requests stay same-origin and the application uses Render's private network for forwarded API and database requests. [Blueprint reference](https://render.com/docs/blueprint-spec) · [supported database extensions](https://render.com/docs/postgresql-extensions)

1. Use an approved revision with passing hosted backend and frontend CI checks. Connect the repository to Render and review the Blueprint's service plans before creating resources.
2. Choose the frontend hostname and set `APP_ORIGIN` to its HTTPS origin, with no path. In GitHub, create an OAuth App with that origin as the homepage and the origin plus `/api/session/github/callback` as the authorization callback. Use a separate OAuth App for local development. [GitHub OAuth app setup](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/creating-an-oauth-app)
3. Enter the same OAuth client ID for both services. Set the OAuth secret and exact callback on the API only. Supply the invited GitHub accounts' numeric IDs as a comma-separated list. An empty production invite list rejects every sign-in.
4. Set the GitHub token on the API and maintenance services, and the OpenRouter key and tool-capable model on the API. Use an app-specific OpenRouter key with a provider-side spend limit. Configure the dashboard environment for any secrets added after Blueprint creation.
5. Once migrations have applied, run `python -m scripts.maintenance seed --apply` as a one-off command on the private backend. Production deployments do not trigger a full re-embed.
6. Use FastAPI's private `/live` for process liveness and `/ready` for database readiness. Compose and the backend image use database readiness. Render monitors the private service's TCP port and the web service's homepage. The health routes do not call models or GitHub.

The backend request budget is 60 seconds. Next.js allows 65 seconds for the private chat or recommendation request and the browser allows 70 seconds. Render's web response limit accommodates this configuration. [Render request timeouts](https://render.com/articles/why-does-my-render-app-time-out-after-30-seconds)

### Maintenance

The Render cron job starts at minute 17 and 47 of each hour in UTC. It attempts up to 100 embeddings per run. The daily 02:17 UTC run also refreshes up to 30 due repositories under a 200-request GitHub budget and runs retention cleanup. Each task has a ten-minute deadline. An advisory lock on a direct PostgreSQL connection prevents overlapping runs through the maintenance entry point. The job logs its task outcomes and exits nonzero on failure. In Render, use the cron run history to investigate failed jobs. [Render cron jobs](https://render.com/docs/cronjobs)

### Resources and estimated cost

| Service | Starting allocation | Estimated monthly USD |
| --- | --- | ---: |
| Next.js web | 0.5 CPU and 512 MB | $7 |
| FastAPI | 1 CPU and 2 GB, one Uvicorn worker | $25 |
| PostgreSQL | 0.5 CPU and 1 GB | $19 plus storage |
| Maintenance | 1 CPU and 2 GB during runs | $1 minimum, then runtime-based |

The estimated floor is **$52 per month** before database storage, variable usage, model charges, and any paid workspace subscription. These are starting allocations. Image size, memory use, and cold-start latency still need measurement with the pinned embedding model. [Render pricing](https://render.com/pricing) · [compute plans](https://render.com/docs/compute-plans) · [cron billing](https://render.com/docs/cronjobs#compute-plans-and-billing)

### Security and rollout

GitHub verifies identity during OAuth, and OpenScout looks up accounts by numeric GitHub ID. The frontend stores only the OpenScout session token in a Secure, HttpOnly, SameSite=Lax cookie on HTTPS. Next.js checks the exact origin for writes and forwards only supported API routes. FastAPI enforces ownership and applies existing request, concurrency, GitHub, and provider limits. The release configuration leaves the API and database on the private network and disables anonymous chat and development sign-in.

The admission limiter runs per process. Because the browser uses a shared proxy, private traffic can share a quota. Use the invited demo configuration for the initial rollout and decide on a shared edge quota before expanding access or scaling workers. Confirm OAuth, expiry and revocation, cross-account isolation, provider redaction, rate limits, backup and restore, and failure handling in the final validation phase.
