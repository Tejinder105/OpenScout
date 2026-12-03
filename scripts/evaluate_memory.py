"""Compare controlled Day 5 request-scoped and Day 6 persistent memory scenarios."""

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from time import perf_counter

from app.schemas.memory import MemoryExtraction, ProfilePreferences
from app.services.agent.provider import ModelTurn, ProviderError
from app.services.memory.context import EXTRACT_MEMORY, build_context, extract_memory
from app.services.memory.merge import PreferenceConflict, effective_profile, merge

DATASET = Path(__file__).resolve().parents[1] / "evaluations/memory_cases.json"


@dataclass
class Message:
    role: str
    content: str


@dataclass
class FixtureModel:
    updates: list[dict]

    async def respond(self, _instructions, _items, schema, _tools):
        assert schema is MemoryExtraction
        return ModelTurn(
            text=json.dumps({"updates": self.updates, "clarification_question": None})
        )


@dataclass
class Scenario:
    turns: int = 0
    extraction_checks: int = 0
    extraction_matches: int = 0
    state_checks: int = 0
    state_matches: int = 0
    recall_checks: int = 0
    day5_recall: int = 0
    day6_recall: int = 0
    rejected_writes: int = 0
    max_estimated_context_tokens: int = 0
    turn_ms: list[float] = field(default_factory=list)

    def check_state(self, condition: bool):
        self.state_checks += 1
        self.state_matches += condition


async def evaluate_case(case: dict) -> Scenario:
    report = Scenario()
    profiles = {}
    day5_profiles = {}
    histories = {}
    for turn in case["turns"]:
        started = perf_counter()
        report.turns += 1
        user = turn.get("user", "owner")
        saved = profiles.get(user, ProfilePreferences())
        if turn.get("new"):
            day5_profiles.pop(user, None)
            histories.pop(user, None)
        day5 = day5_profiles.get(user, ProfilePreferences())
        history = histories.setdefault(user, [])
        context = build_context(
            saved,
            turn["message"],
            instructions=EXTRACT_MEMORY,
            recent=history,
            summary=turn.get("summary"),
        )
        report.max_estimated_context_tokens = max(
            report.max_estimated_context_tokens, context.estimated_tokens
        )

        report.extraction_checks += 1
        try:
            extraction = await extract_memory(
                FixtureModel(turn["updates"]), context, turn["message"]
            )
        except ProviderError:
            report.extraction_matches += bool(turn.get("rejected"))
            report.rejected_writes += profiles.get(user, ProfilePreferences()) != saved
        else:
            report.extraction_matches += not turn.get("rejected")
            persistent = [
                item for item in extraction.updates if item.scope == "persistent"
            ]
            transient = [
                item for item in extraction.updates if item.scope == "temporary"
            ]
            try:
                planned = merge(saved, persistent)
                effective = effective_profile(planned.profile, transient)
            except PreferenceConflict:
                report.check_state(bool(turn.get("conflict")))
                report.rejected_writes += (
                    profiles.get(user, ProfilePreferences()) != saved
                )
            else:
                report.check_state(not turn.get("conflict"))
                profiles[user] = planned.profile
                # The reference retains only current-conversation evidence. Both paths
                # receive the same scripted extraction; a new session resets this state.
                day5_profiles[user] = merge(day5, persistent).profile
                if turn.get("erased"):
                    report.check_state(bool(planned.erased_fields))
                    history.clear()
                for name, expected in turn.get("effective", {}).items():
                    report.check_state(getattr(effective, name) == expected)
                for name, expected in turn.get("recall", {}).items():
                    report.recall_checks += 1
                    report.day5_recall += getattr(day5_profiles[user], name) == expected
                    report.day6_recall += getattr(planned.profile, name) == expected
        history.append(Message("user", turn["message"]))
        if turn.get("assistant"):
            history.append(Message("assistant", turn["assistant"]))
        report.turn_ms.append((perf_counter() - started) * 1000)
    return report


def cases():
    return json.loads(DATASET.read_text(encoding="utf-8-sig"))


async def main() -> None:
    reports = [await evaluate_case(case) for case in cases()]
    count_fields = (
        "turns",
        "extraction_checks",
        "extraction_matches",
        "state_checks",
        "state_matches",
        "recall_checks",
        "day5_recall",
        "day6_recall",
        "rejected_writes",
    )
    result = {
        name: sum(getattr(report, name) for report in reports) for name in count_fields
    }
    result["scenarios"] = len(reports)
    result["max_estimated_context_tokens"] = max(
        report.max_estimated_context_tokens for report in reports
    )
    result["median_memory_turn_ms"] = round(
        median(value for report in reports for value in report.turn_ms), 3
    )
    print(json.dumps(result, indent=2))
    if (
        result["extraction_checks"] != result["extraction_matches"]
        or result["state_checks"] != result["state_matches"]
        or result["recall_checks"] != result["day6_recall"]
        or result["rejected_writes"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
