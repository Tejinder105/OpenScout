"""Opt-in evaluation against the configured model and local issue corpus."""

import asyncio
import json
from pathlib import Path
from statistics import median

from pydantic import ValidationError

from app.database.connection import engine
from app.schemas.agent import AgentRequest
from app.services.agent.provider import (
    ModelClient,
    configured_model,
    connect_model,
    provider_key_configured,
)
from app.services.agent.runner import AgentRun, parse_tool_arguments
from app.services.agent.tools import TOOLS

DATASET = Path(__file__).resolve().parents[1] / "evaluations/agent_cases.json"


def includes(actual: dict, expected: dict) -> bool:
    return all(
        includes(actual.get(key, {}), value)
        if isinstance(value, dict)
        else actual.get(key) == value
        for key, value in expected.items()
    )


class ObservedClient:
    def __init__(self, client: ModelClient):
        self.client = client
        self.calls = []

    async def respond(self, instructions, items, schema, tools):
        turn = await self.client.respond(instructions, items, schema, tools)
        self.calls.extend(turn.calls)
        return turn


async def evaluate() -> None:
    if not provider_key_configured():
        raise SystemExit(
            "Configure the selected provider's API key to run live evaluations."
        )
    cases = json.loads(DATASET.read_text(encoding="utf-8-sig"))
    measurements = []
    try:
        async with connect_model() as provider:
            for case in cases:
                if case.get("mock_only"):
                    continue
                client = ObservedClient(provider)
                execution = AgentRun(AgentRequest(message=case["message"]), client)
                result = await execution.run()
                required_tools = {name for name, _ in case["calls"]}
                actual_tools = {
                    entry["tool"] for entry in execution.trace.tool_executions
                }
                valid_args = 0
                matching_args = 0
                unexpected_calls = 0
                expected_args = dict(case["calls"])
                for call in client.calls:
                    unexpected_calls += call.name not in required_tools
                    try:
                        arguments = TOOLS[call.name].arguments.model_validate(
                            parse_tool_arguments(call.arguments), strict=True
                        )
                    except (KeyError, ValueError, TypeError, ValidationError):
                        continue
                    valid_args += 1
                    if call.name in expected_args:
                        actual = arguments.model_dump()
                        expected = expected_args[call.name]
                        matching_args += all(
                            str(actual.get(key)).casefold()
                            == str(expected[key]).casefold()
                            or (
                                key == "language"
                                and expected[key]
                                in result.preferences.hard_requirements.required_languages
                            )
                            for key in (
                                "language",
                                "repository",
                                "username",
                                "issue_id",
                            )
                            if key in expected
                        )

                hard = case["preferences"].get("hard_requirements", {})
                expected_status = {case["status"]}
                if "search_issues" in required_tools:
                    expected_status.update(("no_results", "partial"))
                measurements.append(
                    {
                        "case": case["id"],
                        "status": result.status,
                        "required_tools_selected": required_tools <= actual_tools,
                        "correct_preferences": includes(
                            result.preferences.model_dump(), case["preferences"]
                        ),
                        "valid_tool_arguments": valid_args,
                        "matching_metadata_arguments": matching_args,
                        "tool_calls": len(client.calls),
                        "unexpected_tool_calls": unexpected_calls,
                        "hard_constraint_violations": sum(
                            (
                                hard.get("required_languages")
                                and row.language not in hard["required_languages"]
                            )
                            or row.language in hard.get("excluded_languages", [])
                            or not set(hard.get("required_labels", [])).issubset(
                                row.labels
                            )
                            or bool(hard.get("excluded_contribution_types"))
                            for row in result.candidates
                        ),
                        "grounded_ids": sum(
                            issue_id in execution.evidence
                            for issue_id in result.candidate_ids
                        ),
                        "returned_ids": len(result.candidate_ids),
                        "task_completed": result.status in expected_status
                        and required_tools <= actual_tools,
                        "latency_ms": result.processing_ms,
                        "input_tokens": execution.trace.input_tokens,
                        "output_tokens": execution.trace.output_tokens,
                    }
                )
    finally:
        await engine.dispose()
    summary = {
        key: sum(row[key] for row in measurements)
        for key in (
            "required_tools_selected",
            "correct_preferences",
            "valid_tool_arguments",
            "matching_metadata_arguments",
            "tool_calls",
            "unexpected_tool_calls",
            "hard_constraint_violations",
            "grounded_ids",
            "returned_ids",
            "task_completed",
        )
    }
    summary["cases"] = len(measurements)
    summary["median_latency_ms"] = median(row["latency_ms"] for row in measurements)
    for key in ("input_tokens", "output_tokens"):
        known = [row[key] for row in measurements if row[key] is not None]
        summary[key] = sum(known) if known else None
    print(
        json.dumps(
            {"model": configured_model(), "summary": summary, "cases": measurements},
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(evaluate())
