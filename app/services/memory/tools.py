import re
from dataclasses import dataclass, replace

from pydantic import Field

from app.schemas.agent import AgentModel, HardRequirements
from app.schemas.memory import PreferenceUpdate, ProfilePreferences
from app.services.agent.tools import TOOLS, SearchArgs, Tool
from app.services.memory.merge import (
    MergeResult,
    PreferenceConflict,
    collection,
    merge,
    supported,
)

_GENERIC_SEARCH = re.compile(
    r"\b(?:something (?:new|else)|what should i work on|another (?:issue|task)|recommend (?:me )?something)\b",
    re.IGNORECASE,
)


class ReadPreferences(AgentModel):
    pass


class WritePreferences(AgentModel):
    updates: list[PreferenceUpdate] = Field(min_length=1, max_length=20)


class ProfileToolResult(AgentModel):
    profile_version: int
    preferences: ProfilePreferences | None = None
    updated_fields: list[str] = Field(default_factory=list)
    pending: bool


def signature(update: PreferenceUpdate) -> str:
    return update.model_dump_json(exclude={"evidence"})


@dataclass
class MemoryTools:
    saved: ProfilePreferences
    projected: MergeResult
    effective: ProfilePreferences
    version: int
    approved: list[PreferenceUpdate]
    latest: str

    @property
    def pending(self) -> bool:
        return bool(self.projected.changes)

    async def read(
        self, _args: ReadPreferences, _hard: HardRequirements
    ) -> ProfileToolResult:
        return ProfileToolResult(
            profile_version=self.version + int(self.pending),
            preferences=self.projected.profile,
            pending=self.pending,
        )

    async def write(
        self, args: WritePreferences, _hard: HardRequirements
    ) -> ProfileToolResult:
        # Identity and the current message were bound by the authenticated service.
        # The model may acknowledge a staged operation, but cannot introduce a new one here.
        approved = {signature(update): update.evidence for update in self.approved}
        if any(
            signature(update) not in approved
            or (
                update.evidence != approved[signature(update)]
                and not supported(update, self.latest, [])
            )
            for update in args.updates
        ):
            raise PreferenceConflict(
                "The update was not authorized by this developer message."
            )
        changes = merge(self.saved, args.updates).changes
        return ProfileToolResult(
            profile_version=self.version + int(self.pending),
            updated_fields=[change.field_name for change in changes],
            pending=self.pending,
        )

    async def search(self, args: SearchArgs, hard: HardRequirements):
        if _GENERIC_SEARCH.search(self.latest):
            themes = collection(
                self.effective.interests
                + self.effective.learning_goals
                + self.effective.preferred_contribution_types
                + self.effective.programming_languages
                + self.effective.preferred_repositories
                + self.effective.frameworks
            )[:6]
            if themes:
                query = (
                    themes[0]
                    if args.mode == "keyword"
                    else f"{args.query}\nDeveloper interests: {', '.join(themes)}"
                )
                args = args.model_copy(update={"query": query[:1000]})
        return await TOOLS["search_issues"].handler(args, hard)

    def registry(self) -> dict[str, Tool]:
        tools = dict(TOOLS)
        tools["search_issues"] = replace(tools["search_issues"], handler=self.search)
        tools["get_user_preferences"] = Tool(
            "get_user_preferences",
            "Read the authenticated user's saved preferences and profile version.",
            ReadPreferences,
            ProfileToolResult,
            2,
            self.read,
        )
        tools["update_user_preferences"] = Tool(
            "update_user_preferences",
            "Acknowledge explicitly requested operations with exact current user-message evidence. The backend persists authorized changes with the successful reply.",
            WritePreferences,
            ProfileToolResult,
            2,
            self.write,
        )
        return tools
