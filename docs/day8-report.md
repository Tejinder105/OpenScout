# Day 8 backend evaluation

Run `36a88b98-2414-4a27-9b1e-4c9b4eabb536` on `2026-12-04T00:50:12.331967+00:00`.
Base revision `7d45d6025b93` with a dirty workspace.
Dataset `day8.1`. Embedding model `sentence-transformers/all-MiniLM-L6-v2@1110a243fdf4706b3f48f1d95db1a4f5529b4d41:v1`.

## Architecture and methodology

The runner seeds an isolated pgvector schema from the fixed 28-issue synthetic snapshot. The development set supports configuration comparison. The held-out set is evaluated separately. Grades 0–3 were assigned to known pairs by the implementing assistant. Independent human review is pending. Precision and NDCG use judged ranks. Unknown pairs are counted in judgment coverage.

## Dataset sizes

- issues — 28
- retrieval queries — 30
- developer profiles — 20
- memory scenarios — 24
- agent fixture cases — 18

## Retrieval quality

| Split | Method | Judged P@10 | Judged NDCG@10 | Judged coverage | P50 ms | P95 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| development | postgres_fts | 1.000 | 0.378 | 0.400 | 10.455 | 14.872 |
| development | exact_semantic | 0.985 | 0.840 | 0.860 | 29.68 | 37.977 |
| development | hnsw_semantic | 0.985 | 0.840 | 0.860 | 46.328 | 55.041 |
| development | hybrid_rrf | 0.986 | 0.901 | 0.913 | 40.828 | 54.873 |
| held_out | postgres_fts | not measured | 0.000 | 0.000 | 8.864 | 11.859 |
| held_out | exact_semantic | 0.833 | 0.833 | 0.600 | 28.965 | 74.456 |
| held_out | hnsw_semantic | 0.833 | 0.833 | 0.600 | 45.36 | 130.795 |
| held_out | hybrid_rrf | 0.833 | 0.833 | 0.600 | 37.911 | 83.539 |

Held-out ANN Recall@10 against exact search was 1.0.

## Personalization quality

| Split | Method | Judged P@10 | Judged NDCG@10 | Judged coverage | P50 ms | P95 ms |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| development | keyword | 0.910 | 0.738 | 0.811 | 30.867 | 54.582 |
| development | semantic | 1.000 | 0.636 | 0.867 | 50.689 | 69.77 |
| development | hybrid | 0.910 | 0.761 | 0.811 | 49.205 | 188.082 |
| development | hybrid_with_profile | 0.914 | 0.888 | 0.810 | 63.001 | 71.689 |
| development | personalized | 0.914 | 0.881 | 0.810 | 93.0 | 109.3 |
| held_out | keyword | 1.000 | 0.648 | 0.800 | 29.638 | 33.4 |
| held_out | semantic | 1.000 | 0.557 | 0.800 | 52.281 | 55.701 |
| held_out | hybrid | 1.000 | 0.640 | 0.800 | 56.461 | 59.856 |
| held_out | hybrid_with_profile | 0.520 | 0.726 | 0.933 | 59.51 | 62.393 |
| held_out | personalized | 0.520 | 0.609 | 0.933 | 78.0 | 78.0 |

## Memory and extraction

Correct recall 28/28, extraction 60/60, and state checks 66/66. Rejected writes recorded as accepted 0.

## End-to-end and verification

- persisted skill — pass
- skill isolation — pass
- conversation ownership — pass
- personalized rank and exposure — pass
- all results verified — pass
- all results grounded — pass
- idempotent exposure — pass
- feedback created — pass
- feedback ownership — pass
- feedback personalization isolated — pass

Availability matched 12/12 fixture checks. False verified results 0.

## Performance and optimization

- Hybrid retrieval before optimization — p50 57.433 ms, DB queries [5].
- Hybrid retrieval after optimization — p50 49.591 ms, DB queries [4].
- GitHub cold — 3 HTTP requests for 2 issues.
- GitHub warm metadata — 1 HTTP requests for 2 issues.
- GitHub warm search cache — 0 HTTP requests for 2 issues.

| Concurrent clients | Samples | P50 ms | P95 ms | Requests/s | Errors |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 | 120.646 | 134.508 | 8.38 | 0 |
| 5 | 15 | 286.302 | 417.484 | 14.19 | 0 |
| 10 | 30 | 523.06 | 747.988 | 13.61 | 0 |
| 20 | 60 | 1207.622 | 2238.998 | 10.49 | 0 |

## Agent, security, and automated regression

168 tests passed, 0 failed, 3 skipped.
37 scripted agent tests passed. The E2E section reports the observed recommendation tool and the full structured run is recorded in JSON.

## Failures and deployment limitations

Zero failed checks in the selected evaluation categories.

GitHub keyword ranking, live agent quality, production API quotas, production scalability, independent human grading, and load CPU/RSS were not measured in this run. The fixture exercises correctness on a small catalog. Per-worker admission controls require a shared limiter at the deployment edge for a fleet-wide quota.
Observability uses structured logs. GitHub Actions runs once the workflow is pushed to the repository.

The JSON report contains per-case results, prompt hashes, configuration, EXPLAIN data, and sample timings.

## Release verification

- **Migration** — `ca927ff50e10` applied on disposable PostgreSQL 17 with pgvector. Upgrade, downgrade, and re-upgrade preserved an account created on the Day 7 schema.
- **Tests and coverage** — 168 passed, three opt-in tests skipped, and 84.0% application line coverage. Feedback route coverage was 95%, feedback persistence 62%, and verification 87%. Coverage below the route layer leaves room for additional concurrency and database-error cases.
- **Style and dependencies** — Ruff lint and formatting passed. Locked dependencies installed locally. GitHub Actions YAML parsed locally and hosted execution is pending.
- **Live GitHub smoke** — two requests retrieved public repository metadata and the requested issue. GitHub reported the issue closed and supplied an ETag. Elapsed time was 1.47 seconds. The smoke did not count a closed issue as available.
- **Isolation and grounding** — all 10 end-to-end assertions passed. The full fixture emitted 58 grounded explanations with zero observed enforceable eligibility violations. All 12 verification outcomes matched their expectations with zero false verifications.
- **Weight experiment** — development judged NDCG@10 was 0.8810 with Day 7 weights and 0.8795 after shifting five points from skills to learning. The development result selected the Day 7 configuration before held-out rescoring. On the held-out scripted comparison, hybrid with profile context reached 0.726 NDCG@10 and reranking reached 0.609. Production weights are unchanged.
- **Cold and warm embeddings** — the last run measured 14.96 seconds for first inference and 18.34 ms p50 for the 25 warm development queries. A separate earlier run took 54.59 seconds to start. The bounded keyword fallback matters during cold starts.
- **Separate live OpenRouter sample** — two of three held-out queries produced personalized ranking. Mean recommendation latency was 9.35 seconds with 4,383 input tokens and 1,570 output tokens. GitHub availability was simulated for this sample. [Measured sample](day8-live-sample.json)

### Day 8 change inventory

| Area | Changed files |
| --- | --- |
| Exposure, feedback and lifecycle | `app/database/feedback_models.py`, `app/database/feedback.py`, `app/database/memory.py`, `app/api/routes/feedback.py`, `app/api/routes/auth.py`, `app/api/routes/recommendations.py`, `app/schemas/feedback.py`, `app/schemas/recommendation.py`, `app/services/recommendation/pipeline.py`, `scripts/cleanup.py`, `migrations/env.py`, `migrations/versions/ca927ff50e10_add_recommendation_feedback.py` |
| Boundaries and observability | `app/api/boundary.py`, `app/telemetry.py`, `app/main.py`, `app/database/connection.py`, `app/api/routes/agent.py`, `app/schemas/errors.py`, `app/schemas/agent.py`, `app/config.py`, `.env.example` |
| Retrieval and provider costs | `app/api/routes/search.py`, `app/services/retrieval.py`, `app/database/retrieval.py`, `app/services/search.py`, `app/schemas/retrieval.py`, `app/schemas/search.py`, `app/services/github.py`, `app/services/agent/provider.py`, `app/services/agent/gemini.py` |
| Evaluation, tests and CI | `evaluations/day8-development.json`, `evaluations/day8-held-out.json`, `scripts/day8_quality.py`, `scripts/day8_runtime.py`, `scripts/evaluate_day8.py`, `tests/test_feedback_day8.py`, `tests/test_recommendations.py`, `.gitignore`, `.github/workflows/backend.yml`, `pyproject.toml`, `uv.lock` |
| Reports | `README.md`, `docs/day8-baseline.md`, `docs/day8-report.md`, `docs/day8-results.json`, `docs/day8-live-sample.json` |

### Before public deployment

Frontend integration can use the tested endpoints and response contract. Public
deployment still needs the migration on its target database, a green hosted CI
run, and verification of trusted proxy configuration and a shared admission
quota if multiple workers or replicas serve requests. A larger independently
graded corpus and a same-ID GitHub keyword capture are needed for general
quality claims. Production-scale load, live agent quality, and CPU/RSS under
load remain unmeasured. Category downranking is deferred.
