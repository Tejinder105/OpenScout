# OpenScout frontend

Next.js App Router with strict TypeScript, Tailwind CSS, and shadcn/ui. The
starter screen browses the public issue catalog and uses FastAPI hybrid search
for submitted queries. Language and beginner filters, pagination, and
system-aware light and dark modes are available.

## Local development

Run the FastAPI application on port 8000 with PostgreSQL migrated to Alembic
head. In a separate terminal, from this directory, run the following.

```powershell
Copy-Item .env.example .env.local
npm ci
npm run dev
```

Open [localhost:3000](http://localhost:3000). Set `BACKEND_API_URL` to a different
FastAPI origin when needed. It is a server-only setting. Set it before starting
development or building for production. The frontend forwards the two catalog
paths on the same origin to FastAPI. The browser uses relative URLs and needs
no CORS configuration for these routes.

## Checks

```text
npm run lint
npm run typecheck
npm run build
```

## Project layout

- `src/app` holds the App Router pages, root layout, and Tailwind theme tokens.
- `src/components/ui` contains the shadcn/ui primitives.
- `src/components` holds the responsive workspace and shared providers.
- `src/lib/catalog-api.ts` defines the typed, validated API client.
- `@/*` resolves to `src/*`.
