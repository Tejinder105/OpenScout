import json
from uuid import uuid4

import pytest

from app.config import settings
from app.schemas.agent import HardRequirements
from app.schemas.memory import PreferenceUpdate, ProfilePreferences
from app.services.memory.context import ContextTooLarge, build_context, estimate_tokens
from app.services.memory.merge import PreferenceConflict, merge, supported
from app.services.memory.tools import MemoryTools, WritePreferences
from scripts.evaluate_memory import Message, cases, evaluate_case


@pytest.mark.asyncio
@pytest.mark.parametrize("case", cases(), ids=lambda case: case["id"])
async def test_memory_evaluation_case(case):
    report = await evaluate_case(case)
    assert report.extraction_checks == report.extraction_matches
    assert report.state_checks == report.state_matches
    assert report.recall_checks == report.day6_recall
    assert report.rejected_writes == 0


def test_context_keeps_restrictions_and_latest_message_within_budget(monkeypatch):
    monkeypatch.setattr(settings, "MEMORY_MAX_CONTEXT_TOKENS", 512)
    facts = ProfilePreferences(
        required_languages=["Python"], excluded_technologies=["React"]
    )
    latest = "Find me something new."
    context = build_context(
        facts,
        latest,
        instructions="Prefer the validated profile.",
        recent=[
            Message("user", "old " * 500),
            Message("assistant", "Latest summary point"),
        ],
        summary="large " * 500,
    )
    assert context.items[-1]["content"] == latest
    assert sum(item["content"] == latest for item in context.items) == 1
    assert "Latest summary point" in [item["content"] for item in context.items]
    assert "old old" not in str(context.items)
    assert "large large" not in str(context.items)
    assert context.estimated_tokens <= 512
    assert (
        "React" in context.items[0]["content"]
        and "Python" in context.items[0]["content"]
    )
    with pytest.raises(ContextTooLarge):
        build_context(
            facts, "too long " * 500, instructions="Prefer the validated profile."
        )


@pytest.mark.asyncio
async def test_memory_tools_accept_only_preapproved_current_user_evidence():
    saved = ProfilePreferences(required_languages=["Python"])
    latest = "I also know Rust."
    write = PreferenceUpdate(
        field="skills", operation="ADD", value=["Rust"], evidence=latest
    )
    assert supported(write, latest, [])
    changes = merge(saved, [write])
    memory = MemoryTools(saved, changes, changes.profile, 4, [write], latest)
    registry = memory.registry()
    write_tool = registry["update_user_preferences"]
    payload = {"updates": [write.model_dump()]}
    with pytest.raises(ValueError):
        write_tool.arguments.model_validate({**payload, "user_id": str(uuid4())})
    args = write_tool.arguments.model_validate(payload)
    first = await write_tool.handler(args, HardRequirements())
    assert first.profile_version == 5 and first.updated_fields == ["skills"]
    assert first == await write_tool.handler(args, HardRequirements())
    alternate_excerpt = write.model_copy(update={"evidence": "I also know Rust"})
    assert first == await write_tool.handler(
        WritePreferences(updates=[alternate_excerpt]), HardRequirements()
    )
    assert saved.skills == []
    malicious = write.model_copy(
        update={"value": ["Swift"], "evidence": "I also know Swift."}
    )
    with pytest.raises(PreferenceConflict):
        await write_tool.handler(
            WritePreferences(updates=[malicious]), HardRequirements()
        )
    schema = registry["get_user_preferences"].definition()
    assert schema["parameters"]["additionalProperties"] is False
    result = await registry["get_user_preferences"].handler(
        registry["get_user_preferences"].arguments(),
        HardRequirements(),
    )
    assert result.preferences.required_languages == ["Python"]
    assert "user_id" not in json.dumps(result.model_dump())


def test_direct_updates_validate_field_types_caps_and_conflicts(monkeypatch):
    monkeypatch.setattr(settings, "MEMORY_MAX_PREFERENCES_PER_FIELD", 1)
    profile = ProfilePreferences(required_languages=["Python"])
    with pytest.raises(PreferenceConflict):
        merge(
            profile,
            [
                PreferenceUpdate(
                    field="excluded_languages", operation="ADD", value=["python"]
                )
            ],
        )
    with pytest.raises(PreferenceConflict):
        merge(
            profile,
            [PreferenceUpdate(field="skills", operation="ADD", value=["Rust", "Go"])],
        )
    with pytest.raises(PreferenceConflict):
        merge(
            profile, [PreferenceUpdate(field="skills", operation="ADD", value="Rust")]
        )
    with pytest.raises(PreferenceConflict):
        merge(
            profile,
            [
                PreferenceUpdate(
                    field="skills",
                    operation="ADD",
                    value=["DATABASE_URL=secretpassword"],
                )
            ],
        )
    assert estimate_tokens("é") >= estimate_tokens("e")


def test_only_explicit_confirmation_promotes_immediately_previous_user_evidence():
    prior = "Only Rust for this search."
    operation = PreferenceUpdate(
        field="required_languages",
        operation="REPLACE",
        value=["Rust"],
        evidence=prior,
    )
    assert supported(operation, "Yes, save that.", [prior, "I know Go."])
    assert not supported(operation, "Yes.", [prior])
    assert not supported(operation, "Yes, save that.", ["Find more issues.", prior])
    assert not supported(
        PreferenceUpdate(
            field="skills", operation="ADD", value=["Rust"], evidence="I know Rust"
        ),
        "Do not save that I know Rust.",
        [],
    )


def test_persistent_intent_can_appear_elsewhere_in_the_same_user_sentence():
    operation = PreferenceUpdate(
        field="required_languages",
        operation="REPLACE",
        value=["Python"],
        scope="persistent",
        evidence="only recommend Python projects",
    )
    assert supported(operation, "From now on, only recommend Python projects.", [])
    assert not supported(operation, "I know Ruby, only recommend Python projects.", [])
    assert not supported(
        operation, "For this search, only recommend Python projects.", []
    )
    assert not supported(
        operation, "Example: from now on, only recommend Python projects.", []
    )
