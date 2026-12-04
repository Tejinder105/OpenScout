"""Unified Day 8 evaluation runner. Defaults to offline provider fixtures."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import subprocess
import sys
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch
from uuid import uuid4
from xml.etree import ElementTree

import httpx
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.config import settings
from app.database.connection import Base
from app.main import app
from app.services import embedding_pipeline, retrieval
from app.services.agent.prompts import AGENT_INSTRUCTIONS, EXTRACT_PREFERENCES
from app.services.agent.provider import OpenRouterClient, configured_model
from app.services.embeddings import embed_query
from app.services.github import GitHubClient, GitHubRequestBudget, github_request_budget
from app.services.memory.context import EXTRACT_MEMORY, SUMMARIZE
from app.services.recommendation import pipeline
from app.services.recommendation.reranker import RUBRIC
from app.telemetry import instrument_database
from scripts import evaluate_memory
from scripts.day8_quality import (
    graded_metrics,
    latency,
    recommendation_quality,
    retrieval_quality,
)
from scripts.day8_runtime import runtime
from scripts.evaluate_recommendations import seed
from scripts.evaluate_retrieval import FIXTURE

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "evaluations"
CATEGORIES = ("retrieval", "personalization", "memory", "runtime", "regression")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(
        ["git", *args],
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        stderr=subprocess.DEVNULL,
    ).strip()


def provenance(paths, live_reranker):
    sources = sorted(
        path
        for directory in ("app", "scripts", "migrations", "tests")
        for path in (ROOT / directory).rglob("*.py")
    )
    return {
        "run_id": str(uuid4()),
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "git_head": git("rev-parse", "HEAD"),
        "dirty_worktree": bool(git("status", "--porcelain")),
        "tracked_diff_sha256": digest(git("diff", "HEAD", "--no-ext-diff").encode()),
        "python_source_sha256": digest(
            json.dumps(
                {
                    path.relative_to(ROOT).as_posix(): digest(path.read_bytes())
                    for path in sources
                },
                sort_keys=True,
            ).encode()
        ),
        "dataset_version": "day8.1",
        "dataset_hashes": {path.name: digest(path.read_bytes()) for path in paths},
        "agent_model_configured": configured_model(),
        "ranking_provider": settings.RERANK_MODEL
        if live_reranker
        else "offline scripted fixture",
        "embedding_model": settings.embedding_model_identity,
        "prompt_versions": {
            name: digest(content.encode())
            for name, content in {
                "agent": AGENT_INSTRUCTIONS,
                "extraction": EXTRACT_PREFERENCES,
                "memory": EXTRACT_MEMORY,
                "summary": SUMMARIZE,
                "reranker": RUBRIC,
            }.items()
        },
        "ranking_weights": settings.recommendation_weights,
        "configuration": {
            name: getattr(settings, name)
            for name in type(settings).model_fields
            if name.startswith(
                (
                    "RETRIEVAL_",
                    "RERANK_",
                    "VERIFICATION_",
                    "RECOMMENDATION_",
                    "AGENT_MAX_",
                    "MEMORY_MAX_",
                )
            )
        },
        "environment": {
            "platform": platform.platform(),
            "processor": platform.processor(),
            "logical_cpus": os.cpu_count(),
            "python": platform.python_version(),
            "load_client": "in-process ASGI transport",
            "load_database": "isolated pgvector schema",
            "provider_calls_in_load": "mocked",
        },
    }


async def memory_checks():
    cases = evaluate_memory.cases()
    results = []
    for case in cases:
        row = await evaluate_memory.evaluate_case(case)
        values = {key: value for key, value in vars(row).items() if key != "turn_ms"}
        values.update(
            case=case.get("id", case.get("name")), latency=latency(row.turn_ms)
        )
        values["passed"] = (
            row.extraction_checks == row.extraction_matches
            and row.state_checks == row.state_matches
            and row.recall_checks == row.day6_recall
            and row.rejected_writes == 0
        )
        results.append(values)
    summary = {
        key: sum(row[key] for row in results)
        for key in (
            "turns",
            "extraction_checks",
            "extraction_matches",
            "state_checks",
            "state_matches",
            "recall_checks",
            "day6_recall",
            "rejected_writes",
        )
    }
    summary["peak_estimated_context_tokens"] = max(
        row["max_estimated_context_tokens"] for row in results
    )
    return {"cases": results, "summary": summary}


def regression_checks():
    with TemporaryDirectory(prefix="openscout-day8-") as directory:
        return covered_regression(Path(directory))


def covered_regression(folder):
    output = folder / "pytest.xml"
    coverage_db = folder / ".coverage"
    coverage_report = folder / "coverage.json"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "run",
            "--source=app",
            f"--data-file={coverage_db}",
            "-m",
            "pytest",
            "-q",
            f"--junitxml={output}",
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "json",
            f"--data-file={coverage_db}",
            "-o",
            str(coverage_report),
        ],
        cwd=ROOT,
        capture_output=True,
        check=False,
    )
    if not output.exists():
        return {
            "exit_code": result.returncode,
            "cases": [],
            "reason": "Pytest did not produce a report.",
        }
    # Local report produced by pytest. Do not copy exception messages or test output with user inputs.
    tests = ElementTree.parse(output).getroot().iter("testcase")
    cases = []
    for row in tests:
        status = next(
            (
                name
                for name in ("failure", "error", "skipped")
                if row.find(name) is not None
            ),
            "passed",
        )
        group = row.attrib.get("classname", "")
        name = row.attrib.get("name", "")
        area = (
            "agent"
            if "test_agent" in group
            else "memory"
            if "test_memory" in group
            else "feedback_security"
            if "feedback" in group
            else "verification_grounding"
            if "recommendations" in group
            else "regression"
        )
        cases.append(
            {
                "case": name,
                "module": group,
                "category": area,
                "status": status,
                "elapsed_ms": float(row.attrib.get("time", "0")) * 1000,
            }
        )
    coverage = (
        json.loads(coverage_report.read_text(encoding="utf-8"))
        if coverage_report.exists()
        else {}
    )
    return {
        "exit_code": result.returncode,
        "coverage": coverage.get("totals"),
        "coverage_by_file": {
            Path(path).as_posix(): row["summary"]
            for path, row in coverage.get("files", {}).items()
        },
        "cases": cases,
        "counts": {
            status: sum(case["status"] == status for case in cases)
            for status in ("passed", "failure", "error", "skipped")
        },
    }


def weight_experiment(development, held_out, configured):
    day7 = settings.recommendation_weights
    candidate = {
        **day7,
        "skill_compatibility": day7["skill_compatibility"] - 0.05,
        "learning_value": day7["learning_value"] + 0.05,
    }

    def quality(records, dataset, weights):
        grades = {case["id"]: case["grades"] for case in dataset}
        values = []
        for case in records:
            method = case["methods"]["personalized"]
            if not method["scores"]:
                continue
            scores = method["scores"]
            ids = sorted(
                (int(issue) for issue in scores),
                key=lambda issue: (
                    -sum(
                        weights[field] * value
                        for field, value in scores[str(issue)].items()
                    ),
                    method["ids"].index(issue),
                ),
            )
            score = graded_metrics(ids, grades[case["case"]])["ndcg_at_10_judged"]
            if score is not None:
                values.append(score)
        return {
            "mean_ndcg": mean(values) if values else None,
            "eligible_cases": len(values),
        }

    before = quality(development["cases"], configured[0]["recommendations"], day7)
    after = quality(development["cases"], configured[0]["recommendations"], candidate)
    selected = (
        candidate if (after["mean_ndcg"] or 0) > (before["mean_ndcg"] or 0) else day7
    )
    return {
        "development_day7": before,
        "development_more_learning": after,
        "selected_for_holdout": selected,
        "holdout_day7": quality(
            held_out["cases"], configured[1]["recommendations"], day7
        ),
        "holdout_selected": quality(
            held_out["cases"], configured[1]["recommendations"], selected
        ),
        "production_weights_changed": False,
        "method": "Fixed returned-candidate rescoring with scripted provider.",
    }


def failures(report):
    issues = []
    if "regression" in report:
        issues.extend(
            {"category": "regression", "case": row["case"], "reason": row["status"]}
            for row in report["regression"]["cases"]
            if row["status"] in ("failure", "error")
        )
        if report["regression"]["exit_code"] and not issues:
            issues.append(
                {"category": "regression", "case": "pytest", "reason": "nonzero exit"}
            )
    for case in report.get("memory", {}).get("cases", []):
        if not case["passed"]:
            issues.append(
                {
                    "category": "memory",
                    "case": case["case"],
                    "reason": "state, recall, or extraction check failed",
                }
            )
    result = report.get("runtime", {})
    for name, value in result.get("end_to_end", {}).get("checks", {}).items():
        if not value:
            issues.append(
                {"category": "end_to_end", "case": name, "reason": "assertion failed"}
            )
    for check in result.get("verification", {}).get("cases", []):
        if not check["passed"]:
            issues.append(
                {
                    "category": "verification",
                    "case": check["mode"],
                    "reason": "availability mismatch",
                }
            )
    for section in ("retrieval", "personalization"):
        for split in report.get(section, {}).values():
            for case in split["cases"]:
                for method, values in case["methods"].items():
                    if values["eligibility_violations"] or values.get(
                        "invented_existing_skills"
                    ):
                        issues.append(
                            {
                                "category": section,
                                "case": case["case"],
                                "reason": f"{method} violated eligibility or profile grounding",
                            }
                        )
    return issues


async def live_github_smoke():
    started = perf_counter()
    budget = GitHubRequestBudget(2)
    token = github_request_budget.set(budget)
    try:
        async with asyncio.timeout(18), GitHubClient() as github:
            repo = await github.get_repository("python", "cpython")
            item = await github.get_issue_snapshot("python", "cpython", 100000, repo.id)
        return {
            "checked_at": datetime.now(UTC).isoformat(),
            "repository": "python/cpython",
            "number": 100000,
            "success": bool(
                item.issue and item.issue.number == 100000 and repo.private is False
            ),
            "issue_state": item.issue.state if item.issue else None,
            "etag": bool(item.etag),
            "external_requests": budget.attempted,
            "elapsed_ms": round((perf_counter() - started) * 1000, 2),
        }
    except (httpx.HTTPError, RuntimeError, OSError, TimeoutError, ValueError) as exc:
        return {
            "success": False,
            "failure_type": type(exc).__name__,
            "external_requests": budget.attempted,
        }
    finally:
        github_request_budget.reset(token)


async def evaluate(categories, live_reranker, live_github):
    paths = [
        DIRECTORY / file
        for file in (
            "day8-development.json",
            "day8-held-out.json",
            "agent_cases.json",
            "memory_cases.json",
        )
    ] + [FIXTURE]
    datasets = [json.loads(path.read_text(encoding="utf-8-sig")) for path in paths[:2]]
    snapshot = json.loads(FIXTURE.read_text(encoding="utf-8"))
    report = {
        "metadata": provenance(paths, live_reranker),
        "dataset_sizes": {
            "issues": len(snapshot["issues"]),
            "retrieval_queries": sum(len(data["retrieval"]) for data in datasets),
            "developer_profiles": sum(
                len(data["recommendations"]) for data in datasets
            ),
            "memory_scenarios": len(evaluate_memory.cases()),
            "agent_fixture_cases": len(
                json.loads(paths[2].read_text(encoding="utf-8-sig"))
            ),
        },
    }
    if "regression" in categories:
        report["regression"] = await asyncio.to_thread(regression_checks)
    if live_github:
        report["live_github_smoke"] = await live_github_smoke()
    if "memory" in categories:
        report["memory"] = await memory_checks()
    if not {"retrieval", "personalization", "runtime"} & set(categories):
        return report

    schema = f"day8_eval_{uuid4().hex}"
    engine = create_async_engine(
        os.environ["TEST_DATABASE_URL"], pool_size=5, max_overflow=5, pool_timeout=3
    )
    instrument_database(engine)
    scoped = engine.execution_options(schema_translate_map={None: schema})
    sessions = async_sessionmaker(scoped, expire_on_commit=False)
    try:
        async with scoped.begin() as connection:
            await connection.execute(CreateSchema(schema))
            await connection.run_sync(Base.metadata.create_all)
        await seed(sessions, datetime(2026, 12, 1, tzinfo=UTC))
        with ExitStack() as stack:
            for service in (embedding_pipeline, retrieval, pipeline):
                stack.enter_context(
                    patch.object(service, "AsyncSessionLocal", sessions)
                )
            start = perf_counter()
            await embed_query("FastAPI")
            report["cold_embedding_ms"] = round((perf_counter() - start) * 1000, 3)
            embedded = await embedding_pipeline.process_embeddings(batch_size=32)
            report["embedding"] = vars(embedded)
            if embedded.failed:
                raise RuntimeError("Evaluation fixture embeddings failed")
            if "retrieval" in categories:
                report["retrieval"] = {
                    item["split"]: await retrieval_quality(
                        sessions, schema, snapshot, item["retrieval"]
                    )
                    for item in datasets
                }
            if "personalization" in categories:
                if live_reranker:
                    # A separate bounded sample with at most two model calls per case.
                    async with OpenRouterClient.connect(max_retries=0) as sdk:
                        client = OpenRouterClient(
                            sdk,
                            model=settings.RERANK_MODEL,
                            max_output_tokens=settings.RERANK_MAX_OUTPUT_TOKENS,
                        )
                        report["live_sample"] = await recommendation_quality(
                            datasets[1]["recommendations"][:3], client
                        )
                report["personalization"] = {
                    item["split"]: await recommendation_quality(item["recommendations"])
                    for item in datasets
                }
                report["weight_experiment"] = weight_experiment(
                    report["personalization"]["development"],
                    report["personalization"]["held_out"],
                    datasets,
                )
            if "runtime" in categories:
                report["runtime"] = await runtime(sessions, snapshot)
    finally:
        async with engine.begin() as connection:
            await connection.execute(DropSchema(schema, cascade=True, if_exists=True))
        await engine.dispose()
    report["openapi_paths"] = len(app.openapi()["paths"])
    return report


def markdown(report):
    metadata = report["metadata"]
    lines = [
        "# Day 8 backend evaluation",
        "",
        f"Run `{metadata['run_id']}` on `{metadata['timestamp_utc']}`.",
        f"Base revision `{metadata['git_head'][:12]}` with {'a dirty workspace' if metadata['dirty_worktree'] else 'a clean workspace'}.",
        f"Dataset `{metadata['dataset_version']}`. Embedding model `{metadata['embedding_model']}`.",
        "",
        "## Architecture and methodology",
        "",
        (
            "The runner seeds an isolated pgvector schema from the fixed 28-issue synthetic snapshot. "
            "The development set supports configuration comparison. The held-out set is evaluated separately. "
            "Grades 0–3 were assigned to known pairs by the implementing assistant. Independent human review is pending. "
            "Precision and NDCG use judged ranks. Unknown pairs are counted in judgment coverage."
        ),
        "",
        "## Dataset sizes",
        "",
        *[
            f"- {key.replace('_', ' ')} — {value}"
            for key, value in report["dataset_sizes"].items()
        ],
    ]
    for category in ("retrieval", "personalization"):
        if category not in report:
            continue
        lines.extend(
            [
                "",
                f"## {category.capitalize()} quality",
                "",
                "| Split | Method | Judged P@10 | Judged NDCG@10 | Judged coverage | P50 ms | P95 ms |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for split, data in report[category].items():
            for method, summary in data["summary"].items():
                numbers = [
                    summary.get(key)
                    for key in (
                        "precision_at_10_judged",
                        "ndcg_at_10_judged",
                        "judged_at_10",
                    )
                ]
                formatted = [
                    f"{result:.3f}" if result is not None else "not measured"
                    for result in numbers
                ]
                timing = summary["latency"]
                lines.append(
                    f"| {split} | {method} | {' | '.join(formatted)} | {timing['p50_ms']} | {timing['p95_ms']} |"
                )
        if category == "retrieval":
            lines.append(
                f"\nHeld-out ANN Recall@10 against exact search was {report[category]['held_out']['ann_recall_at_10']}."
            )
    memory = report.get("memory", {}).get("summary")
    if memory:
        lines.extend(
            [
                "",
                "## Memory and extraction",
                "",
                (
                    f"Correct recall {memory['day6_recall']}/{memory['recall_checks']}, "
                    f"extraction {memory['extraction_matches']}/{memory['extraction_checks']}, and state checks "
                    f"{memory['state_matches']}/{memory['state_checks']}. Rejected writes recorded as accepted {memory['rejected_writes']}."
                ),
            ]
        )
    runtime_report = report.get("runtime")
    if runtime_report:
        lines.extend(["", "## End-to-end and verification", ""])
        for key, value in runtime_report["end_to_end"]["checks"].items():
            lines.append(f"- {key.replace('_', ' ')} — {'pass' if value else 'fail'}")
        verified = runtime_report["verification"]
        lines.extend(
            [
                "",
                f"Availability matched {verified['correct']}/{len(verified['cases'])} fixture checks. False verified results {verified['false_verified']}.",
                "",
                "## Performance and optimization",
                "",
            ]
        )
        opt = runtime_report["optimization"]
        for name, values in opt["retrieval"].items():
            lines.append(
                f"- Hybrid retrieval {name} optimization — p50 {values['latency']['p50_ms']} ms, DB queries {values['db_counts']}."
            )
        for row in opt["github_metadata_and_search_cache"]:
            lines.append(
                f"- GitHub {row['phase'].replace('_', ' ')} — {row['external_requests']} HTTP requests for {row['result_count']} issues."
            )
        lines.extend(
            [
                "",
                "| Concurrent clients | Samples | P50 ms | P95 ms | Requests/s | Errors |",
                "| ---: | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for row in runtime_report["load"]:
            timing = row["latency"]
            lines.append(
                f"| {row['concurrency']} | {timing['n']} | {timing['p50_ms']} | {timing['p95_ms']} | {row['throughput_per_second']} | {row['errors']} |"
            )
    if "regression" in report:
        counts = report["regression"]["counts"]
        agents = [
            case
            for case in report["regression"]["cases"]
            if case["category"] == "agent"
        ]
        lines.extend(
            [
                "",
                "## Agent, security, and automated regression",
                "",
                f"{counts['passed']} tests passed, {counts['failure'] + counts['error']} failed, {counts['skipped']} skipped.",
                (
                    f"{sum(case['status'] == 'passed' for case in agents)} scripted agent tests passed. "
                    "The E2E section reports the observed recommendation tool and the full structured run is recorded in JSON."
                ),
            ]
        )
    if "live_sample" in report:
        result = report["live_sample"]["cases"]
        live = [row["methods"]["personalized"] for row in result]
        lines.extend(
            [
                "",
                "## Bounded live OpenRouter sample",
                "",
                (
                    f"{sum(row['returned_method'] == 'personalized_llm' for row in live)}/{len(result)} queries returned personalized ranking. "
                    f"Observed input tokens {sum(row['input_tokens'] or 0 for row in live)} and output tokens {sum(row['output_tokens'] or 0 for row in live)}. "
                    f"Mean recommendation latency {mean(row['elapsed_ms'] for row in live):.2f} ms. GitHub availability used a fixture."
                ),
            ]
        )
    lines.extend(["", "## Failures and deployment limitations", ""])
    if report["failed_cases"]:
        lines.extend(
            f"- {row['category']} / {row['case']} — {row['reason']}"
            for row in report["failed_cases"]
        )
    else:
        lines.append("Zero failed checks in the selected evaluation categories.")
    lines.extend(
        [
            "",
            (
                "GitHub keyword ranking, live agent quality, production API quotas, production scalability, independent human grading, and load CPU/RSS were not measured in this run. "
                "The fixture exercises correctness on a small catalog. Per-worker admission controls require a shared limiter at the deployment edge for a fleet-wide quota."
            ),
            "Observability uses structured logs. GitHub Actions runs once the workflow is pushed to the repository.",
            "",
            "The JSON report contains per-case results, prompt hashes, configuration, EXPLAIN data, and sample timings.",
        ]
    )
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--category", choices=CATEGORIES, action="append")
    parser.add_argument("--output", type=Path, default=ROOT / "test-results" / "day8")
    parser.add_argument("--live-reranker", action="store_true")
    parser.add_argument("--live-github", action="store_true")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    report = asyncio.run(
        evaluate(args.category or CATEGORIES, args.live_reranker, args.live_github)
    )
    report["failed_cases"] = failures(report)
    (args.output / "day8-results.json").write_text(
        json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8"
    )
    (args.output / "day8-report.md").write_text(markdown(report), encoding="utf-8")
    print(
        f"Run {report['metadata']['run_id']} wrote JSON and Markdown to {args.output}"
    )
    return int(bool(report["failed_cases"]))


if __name__ == "__main__":
    raise SystemExit(main())
