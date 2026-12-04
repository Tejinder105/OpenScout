import asyncio
import logging
from dataclasses import replace
from hashlib import sha256
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import select

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.memory import (
    ChatStart,
    MemoryConflict,
    abandon_chat,
    finish_chat,
    get_profile,
    start_chat,
)
from app.database.models import GitHubIssue, Repository
from app.schemas.agent import AgentCandidate, AgentRequest, HardRequirements
from app.schemas.memory import ChatResponse
from app.schemas.recommendation import RecommendationResponse
from app.schemas.recommendation_request import RecommendationRequest
from app.services.agent.prompts import AGENT_INSTRUCTIONS
from app.services.agent.provider import ModelClient, ProviderError, connect_model
from app.services.agent.runner import AgentRun, PreparedAgentContext
from app.services.agent.tools import SearchResult, Tool
from app.services.memory.context import (
    EXTRACT_MEMORY,
    MEMORY_AGENT_CONTEXT,
    ContextTooLarge,
    build_context,
    extract_memory,
    input_tokens_left,
    summarize,
)
from app.services.memory.merge import (
    PreferenceConflict,
    agent_preferences,
    effective_profile,
    merge,
    supported,
)
from app.services.memory.privacy import redact, safe_value
from app.services.memory.tools import MemoryTools, ProfileToolResult
from app.services.recommendation.pipeline import recommend
from app.services.recommendation.verification import replay_is_current

logger = logging.getLogger(__name__)


class MemoryAgentRun(AgentRun):
    recommendation: RecommendationResponse | None = None

    def prepare_result(self, result) -> str:
        if isinstance(result, RecommendationResponse):
            self.recommendation = result
            return "{}"
        output = super().prepare_result(result)
        if isinstance(result, ProfileToolResult):
            if result.updated_fields:
                self.lookup_messages.append(
                    "I validated the requested preference updates."
                )
            else:
                self.lookup_messages.append("I found your saved developer preferences.")
        return output

    def authoritative_result(self, tool_name: str) -> ChatResponse | None:
        if tool_name != "recommend_issues":
            return None
        result = self.recommendation
        if result is None:
            self.incomplete("The recommendation tool could not complete the request.")
            return ChatResponse(
                **self.response("partial", self.warnings[-1]).model_dump()
            )
        if result.partial:
            self.partial = True
        for limitation in result.limitations:
            if limitation not in self.warnings:
                self.warnings.append(limitation)
        candidates = [
            AgentCandidate(
                issue_id=row.issue_id,
                title=row.title,
                repository=row.repository.full_name,
                url=row.url,
                language=row.repository.language,
                labels=row.labels,
                availability="verified_open_unassigned",
                verified_at=row.availability.checked_at,
            )
            for row in result.recommendations
        ]
        status = "partial" if self.partial else "results"
        message = (
            f"Found {len(candidates)} verified contribution opportunities."
            if candidates
            else "No issues passed recommendation and availability checks."
        )
        return ChatResponse(
            **self.response(
                status,
                message,
                candidates=candidates,
                candidate_ids=[row.issue_id for row in candidates],
            ).model_dump(),
            recommendation=result,
        )


def initial_response(
    started: ChatStart, status, message: str, *, partial=False
) -> ChatResponse:
    return ChatResponse(
        status=status,
        message=message,
        request_id=str(started.request_id),
        conversation_id=started.conversation_id,
        profile_version=started.profile_version,
        preferences=agent_preferences(started.profile),
        processing_ms=0,
        partial=partial,
        clarification_question=message if status == "clarification" else None,
    )


async def plan_and_run(
    started: ChatStart,
    request: AgentRequest,
    model: ModelClient,
    deadline: float,
    user_id: UUID,
):
    username = request.github_username or started.github_username
    extraction = build_context(
        started.profile,
        request.message,
        instructions=EXTRACT_MEMORY,
        recent=started.recent,
        summary=started.summary,
        username=username,
    )
    proposal = await extract_memory(model, extraction, request.message)
    if proposal.clarification_question or any(
        update.clarification_required for update in proposal.updates
    ):
        question = (
            proposal.clarification_question
            or "Which preference should change, and should it apply to future searches?"
        )
        return (
            initial_response(started, "clarification", question),
            None,
            None,
            extraction.estimated_tokens,
        )

    durable = [update for update in proposal.updates if update.scope == "persistent"]
    temporary = [update for update in proposal.updates if update.scope == "temporary"]
    try:
        projected = merge(started.profile, durable)
        effective = effective_profile(projected.profile, temporary)
    except (PreferenceConflict, ValidationError):
        question = "The proposed preference change conflicts with saved preferences or their allowed values. Which requirement should apply, and is it for this search only?"
        return (
            initial_response(started, "clarification", question),
            None,
            None,
            extraction.estimated_tokens,
        )

    memory = MemoryTools(
        started.profile,
        projected,
        effective,
        started.profile_version,
        durable,
        request.message,
    )
    registry = memory.registry()
    trusted_candidates = {}

    async def collect_search(args, hard):
        result = await memory.search(args, hard)
        if isinstance(result, SearchResult):
            for row in result.candidates:
                trusted_candidates.setdefault(row.issue_id, row)
        return result

    async def recommend_issues(args: RecommendationRequest, _hard: HardRequirements):
        if any(
            not supported(update, request.message, context.prior_user)
            for update in args.temporary_preferences
        ):
            raise ValueError("Temporary preferences lack developer evidence")
        return await recommend(
            user_id,
            args,
            profile=effective,
            previous=trusted_candidates,
            approved=proposal.updates,
            source_query=request.message,
            deadline=deadline - 0.2,
            request_id=str(started.request_id),
        )

    registry["search_issues"] = replace(
        registry["search_issues"], handler=collect_search
    )
    registry["recommend_issues"] = Tool(
        "recommend_issues",
        "Return ranked and verified personalized issues for the authenticated developer. The backend supplies saved preferences and executes the final result.",
        RecommendationRequest,
        RecommendationResponse,
        settings.RECOMMENDATION_TIMEOUT_SECONDS,
        recommend_issues,
    )
    instructions = (
        AGENT_INSTRUCTIONS
        + MEMORY_AGENT_CONTEXT
        + (
            "\nFor personalized contribution suggestions, call recommend_issues directly. "
            "Use search_issues for ordinary browsing. Use temporary_preferences only for "
            "explicit current changes with verbatim developer evidence. An empty list uses "
            "the already validated effective profile. The recommendation tool ends the turn."
        )
    )
    context = build_context(
        effective,
        request.message,
        instructions=instructions,
        definitions=[tool.definition() for tool in registry.values()],
        recent=[] if projected.erased_fields else started.recent,
        summary=None if projected.erased_fields else started.summary,
        username=username,
        pending_updates=durable if projected.changes else None,
    )
    run = MemoryAgentRun(
        request.model_copy(update={"github_username": username}),
        model,
        prepared=PreparedAgentContext(
            instructions,
            context.items,
            agent_preferences(effective),
            registry,
            context.prior_user,
            frozenset(
                issue_id
                for request_id in context.prior_assistant_requests
                for issue_id in started.candidate_references.get(request_id, [])
            ),
            input_tokens_left=input_tokens_left,
            optional_items=context.optional_items,
        ),
        request_id=str(started.request_id),
    )
    result = await run.run()
    response = ChatResponse.model_validate(result.model_dump())
    response.conversation_id = started.conversation_id
    summary = None
    remaining = deadline - asyncio.get_running_loop().time()
    if (
        started.older
        and result.status not in ("error", "clarification")
        and not projected.erased_fields
        and remaining > 3
    ):
        try:
            async with asyncio.timeout(min(6, remaining - 1)):
                summary = await summarize(model, started.summary, started.older)
        except TimeoutError:
            pass
    return (
        response,
        projected,
        summary,
        max(extraction.estimated_tokens, context.estimated_tokens),
    )


async def chat_with_memory(
    user_id: UUID,
    request: AgentRequest,
    idempotency_key: str | None,
    model: ModelClient | None = None,
) -> ChatResponse:
    clock = asyncio.get_running_loop().time
    begin = clock()
    request = request.model_copy(update={"message": redact(request.message)})
    fingerprint = sha256(request.model_dump_json().encode("utf-8")).hexdigest()
    async with AsyncSessionLocal.begin() as db:
        started = await start_chat(
            db,
            user_id,
            request.conversation_id,
            idempotency_key=idempotency_key or str(uuid4()),
            fingerprint=fingerprint,
            text=request.message,
        )
        if isinstance(started, ChatResponse) and started.recommendation:
            ids = [row.issue_id for row in started.recommendation.recommendations]
            rows = await db.execute(
                select(GitHubIssue, Repository)
                .join(Repository, Repository.id == GitHubIssue.repository_id)
                .where(GitHubIssue.id.in_(ids))
            )
            stored = {issue.id: (issue, repo) for issue, repo in rows}
            profile = await get_profile(db, user_id)
            if started.profile_version != profile.profile_version or any(
                not replay_is_current(row, stored.get(row.issue_id))
                for row in started.recommendation.recommendations
            ):
                raise MemoryConflict(
                    "These recommendations are stale. Use a new idempotency key."
                )
            for row in started.recommendation.recommendations:
                row.availability.source = "cache"
    if isinstance(started, ChatResponse):
        return started

    projected = summary = None
    tokens = 0
    try:
        deadline = begin + settings.AGENT_TIMEOUT_SECONDS
        try:
            async with asyncio.timeout_at(deadline):
                if model is None:
                    async with connect_model() as client:
                        response, projected, summary, tokens = await plan_and_run(
                            started, request, client, deadline, user_id
                        )
                else:
                    response, projected, summary, tokens = await plan_and_run(
                        started, request, model, deadline, user_id
                    )
        except (ProviderError, TimeoutError):
            response = initial_response(
                started, "error", "The model provider could not complete this request."
            )
        except ContextTooLarge:
            response = initial_response(
                started,
                "clarification",
                "The latest message and saved restrictions exceed the context budget. Could you shorten your request?",
            )

        if (
            projected is not None
            and projected.changes
            and not response.candidates
            and response.recommendation is None
            and response.status not in ("error", "clarification")
        ):
            response.message = "I updated your saved developer preferences."
            if not response.partial:
                response.status = "results"
        response.processing_ms = round((clock() - begin) * 1000, 2)
        response = ChatResponse.model_validate(
            safe_value(response.model_dump(mode="json"))
        )
        async with AsyncSessionLocal.begin() as db:
            response = await finish_chat(
                db, user_id, started, response, projected, summary
            )
    except (Exception, asyncio.CancelledError):
        # Mark the receipt terminal if the turn failed after reserving its sequence.
        # A crashed worker is covered by the short request lease.
        async with AsyncSessionLocal.begin() as db:
            await abandon_chat(db, user_id, started.request_id)
        raise
    logger.info(
        "memory_request request_id=%s status=%s estimated_context_tokens=%s latency_ms=%s updates=%s",
        started.request_id,
        response.status,
        tokens,
        response.processing_ms,
        len(response.preference_updates),
    )
    return response
