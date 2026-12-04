import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.schemas.agent import (
    AgentDecision,
    AgentRequest,
    AgentResponse,
    DeveloperPreferences,
)
from app.services.agent.preferences import extract_preferences, request_items
from app.services.agent.prompts import AGENT_INSTRUCTIONS
from app.services.agent.provider import (
    ModelClient,
    ModelTurn,
    ProviderError,
    ToolCall,
    configured_model,
    connect_model,
)
from app.services.agent.tools import (
    TOOLS,
    Availability,
    IssueArgs,
    IssueDetails,
    ProfileArgs,
    ProfileResult,
    RepositoryResult,
    SearchResult,
    Tool,
    resolve_candidates,
)
from app.services.embeddings import EmbeddingError
from app.services.github import (
    GitHubBudgetExceeded,
    GitHubRateLimitError,
    GitHubRequestBudget,
    github_request_budget,
)

logger = logging.getLogger(__name__)
SEMANTIC_WARNING = (
    "Available metadata cannot verify all of your requirements or exclusions. "
    "Candidates are withheld until those conditions can be checked."
)


@dataclass
class Trace:
    model_calls: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    tool_calls: int = 0
    tool_names: list[str] = field(default_factory=list)
    tool_executions: list[dict] = field(default_factory=list)
    search_calls: int = 0
    search_fallbacks: int = 0
    validation_failures: int = 0

    def record_tokens(self, turn: ModelTurn) -> None:
        if turn.input_tokens is not None:
            self.input_tokens = (self.input_tokens or 0) + turn.input_tokens
        if turn.output_tokens is not None:
            self.output_tokens = (self.output_tokens or 0) + turn.output_tokens


@dataclass(frozen=True)
class PreparedAgentContext:
    instructions: str
    items: list[dict]
    preferences: DeveloperPreferences
    tools: dict[str, Tool]
    prior_user_messages: list[str]
    prior_candidate_ids: frozenset[int] = frozenset()
    input_tokens_left: Callable[[str, list[dict], list[dict]], int] | None = None
    optional_items: list[dict] = field(default_factory=list)


def serialize(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def parse_tool_arguments(text: str) -> dict:
    def unique_fields(pairs):
        values = {}
        for name, value in pairs:
            if name in values:
                raise ValueError("Duplicate argument field")
            values[name] = value
        return values

    if len(text) > 8000:
        raise ValueError("Tool arguments too large")
    arguments = json.loads(text, object_pairs_hook=unique_fields)
    if not isinstance(arguments, dict):
        raise TypeError("Tool arguments must be an object")
    return arguments


class AgentRun:
    def __init__(
        self,
        request: AgentRequest,
        client: ModelClient | None,
        *,
        prepared: PreparedAgentContext | None = None,
        request_id: str | None = None,
    ):
        self.request = request
        self.client = client
        self.trace = Trace()
        self.request_id = request_id or str(uuid4())
        self.clock = asyncio.get_running_loop().time
        self.started_at = self.clock()
        self.preferences = DeveloperPreferences()
        self.budget = GitHubRequestBudget(settings.AGENT_MAX_GITHUB_REQUESTS)
        self.cache: dict[tuple[str, str], str] = {}
        self.call_ids: set[str] = set()
        self.evidence: dict[int, datetime] = {}
        self.availability: dict[int, Availability] = {}
        self.lookup_messages: list[str] = []
        self.lookup_answered = False
        self.warnings: list[str] = []
        self.partial = False
        self.prepared = prepared
        self.tools = prepared.tools if prepared else TOOLS
        self.tool_output_limit = settings.AGENT_TOOL_OUTPUT_CHARS

    async def respond(self, instructions, items, schema, tools) -> ModelTurn:
        self.trace.model_calls += 1
        turn = await self.client.respond(instructions, items, schema, tools)
        self.trace.record_tokens(turn)
        return turn

    def invalid(self) -> None:
        self.trace.validation_failures += 1

    def incomplete(self, warning: str) -> None:
        self.partial = True
        if warning not in self.warnings:
            self.warnings.append(warning)

    async def execute_call(self, call: ToolCall) -> str:
        self.trace.tool_calls += 1
        tool = self.tools.get(call.name)
        self.trace.tool_names.append(tool.name if tool else "unknown")
        if tool is None:
            self.invalid()
            return serialize({"error": "unknown_tool"})
        try:
            args = tool.arguments.model_validate(
                parse_tool_arguments(call.arguments), strict=True
            )
        except (ValueError, TypeError, RecursionError):
            self.invalid()
            return serialize({"error": "invalid_arguments"})
        supplied = [self.request.message, self.request.github_username or ""]
        supplied.extend(
            message.content
            for message in self.request.conversation
            if message.role == "user"
        )
        if self.prepared:
            supplied.extend(self.prepared.prior_user_messages)
        if isinstance(args, ProfileArgs):
            name = re.compile(
                rf"(?<![a-z0-9-]){re.escape(args.username)}(?![a-z0-9-])", re.IGNORECASE
            )
            if not any(name.search(message) for message in supplied):
                self.invalid()
                return serialize({"error": "username_not_supplied"})
        if (
            isinstance(args, IssueArgs)
            and args.issue_id not in self.evidence
            and (
                self.prepared is None
                or args.issue_id not in self.prepared.prior_candidate_ids
            )
            and not any(
                re.search(rf"(?<!\d){args.issue_id}(?!\d)", message)
                for message in supplied
            )
        ):
            self.invalid()
            return serialize({"error": "issue_id_not_supplied_or_found"})
        key = (tool.name, serialize(args.model_dump(mode="json")))
        if key in self.cache:
            return self.cache[key]
        if tool.name == "search_issues":
            if self.trace.search_calls >= settings.AGENT_MAX_SEARCH_CALLS:
                self.incomplete("The search budget was reached.")
                return serialize({"error": "search_budget_exhausted"})
            self.trace.search_calls += 1

        start = self.clock()
        try:
            async with asyncio.timeout(tool.timeout):
                result = tool.response.model_validate(
                    await tool.handler(args, self.preferences.hard_requirements)
                )
                payload = self.prepare_result(result)
        except TimeoutError:
            self.incomplete("A tool timed out.")
            payload = serialize({"error": "tool_timeout"})
        except GitHubRateLimitError:
            self.incomplete("GitHub rate-limited a tool request.")
            payload = serialize({"error": "github_rate_limited"})
        except GitHubBudgetExceeded:
            self.incomplete("The GitHub request budget was reached.")
            payload = serialize({"error": "github_budget_exhausted"})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (404, 410):
                self.lookup_messages.append(
                    "GitHub did not find the requested public record."
                )
                payload = serialize({"error": "not_found"})
            else:
                self.incomplete("GitHub did not return the requested data.")
                payload = serialize({"error": "github_unavailable"})
        except httpx.HTTPError:
            self.incomplete("GitHub did not return the requested data.")
            payload = serialize({"error": "github_unavailable"})
        except (
            SQLAlchemyError,
            EmbeddingError,
            ValueError,
            KeyError,
            TypeError,
        ):
            self.incomplete("A tool could not return usable data.")
            payload = serialize({"error": "tool_unavailable"})
        finally:
            self.trace.tool_executions.append(
                {
                    "tool": tool.name,
                    "duration_ms": round((self.clock() - start) * 1000, 2),
                }
            )
        self.cache[key] = payload
        return payload

    def prepare_result(self, result) -> str:
        payload = result.model_dump(mode="json")
        if isinstance(result, SearchResult):
            self.trace.search_fallbacks += int(result.fallback_triggered)
            if result.partial:
                self.incomplete("Search coverage was incomplete.")
            while (
                payload["candidates"]
                and len(serialize(payload).encode("utf-8")) > self.tool_output_limit
            ):
                payload["candidates"].pop()
            if len(payload["candidates"]) < len(result.candidates):
                self.incomplete("The tool response reached its size limit.")
                payload["partial"] = True
                payload["partial_reason"] = (
                    payload["partial_reason"] or "tool_output_limit"
                )
            for issue in result.candidates[: len(payload["candidates"])]:
                self.evidence[issue.issue_id] = issue.recorded_at
        if (
            isinstance(result, IssueDetails)
            and result.issue
            and len(serialize(payload).encode("utf-8")) > self.tool_output_limit
        ):
            payload["issue"]["excerpt"] = ""
            payload["issue"]["labels"] = []
            self.incomplete("The tool response reached its size limit.")
        if len(serialize(payload).encode("utf-8")) > self.tool_output_limit:
            self.incomplete("The tool response reached its size limit.")
            return serialize({"error": "tool_output_limit"})

        if isinstance(result, IssueDetails):
            if result.issue:
                self.lookup_answered = True
                self.evidence[result.issue.issue_id] = result.issue.recorded_at
                assignment = "assigned" if result.issue.assigned else "unassigned"
                self.lookup_messages.append(
                    f"Issue {result.issue.issue_id} is recorded as {result.issue.state} and {assignment}. "
                    f"Its title is {result.issue.title}."
                )
            else:
                self.lookup_messages.append(
                    "I could not find that issue in the database."
                )
            if result.availability:
                self.record_availability(result.availability)
        if isinstance(result, Availability):
            self.record_availability(result)
        if isinstance(result, RepositoryResult):
            repo = result.repository
            self.lookup_answered |= repo is not None
            self.lookup_messages.append(
                f"{repo.name} has {repo.stars:,} stars and reports {repo.language or 'no primary language'}."
                if repo
                else "I could not find that public repository."
            )
        if isinstance(result, ProfileResult):
            self.lookup_answered = True
            summary = f"{result.username} has {result.public_repositories:,} public repositories."
            if result.observed_languages:
                summary += f" Sampled repository languages: {', '.join(result.observed_languages)}. {result.evidence_note}"
            self.lookup_messages.append(summary)
        return serialize(payload)

    def authoritative_result(self, tool_name: str) -> AgentResponse | None:
        return None

    def record_availability(self, availability: Availability) -> None:
        self.availability[availability.issue_id] = availability
        self.lookup_answered |= availability.status in {
            "open_unassigned",
            "unavailable",
        }
        if availability.status == "open_unassigned":
            self.evidence.setdefault(availability.issue_id, availability.checked_at)
            message = f"GitHub confirmed issue {availability.issue_id} is open and unassigned."
        elif availability.status == "unavailable":
            message = f"GitHub did not confirm issue {availability.issue_id} as open and unassigned."
        else:
            self.incomplete("Live issue availability could not be verified.")
            message = f"I could not verify issue {availability.issue_id}."
        self.lookup_messages.append(message)

    def remaining_input(
        self,
        instructions: str,
        items: list[dict],
        definitions: list[dict],
        reserve: int = 0,
    ) -> int | None:
        if self.prepared is None or self.prepared.input_tokens_left is None:
            return None
        budget = self.prepared.input_tokens_left
        remaining = budget(instructions, items, definitions)
        for old in self.prepared.optional_items:
            if remaining >= reserve:
                break
            for index, item in enumerate(items):
                if item is old:
                    items.pop(index)
                    remaining = budget(instructions, items, definitions)
                    break
        return remaining

    async def run_loop(self) -> AgentResponse:
        instructions = AGENT_INSTRUCTIONS
        if self.prepared:
            self.preferences = self.prepared.preferences
            items = list(self.prepared.items)
            instructions = self.prepared.instructions
        else:
            extraction = await extract_preferences(
                self.request, self.respond, self.invalid
            )
            self.preferences = extraction.preferences
            if extraction.clarification_question:
                return self.clarification(extraction.clarification_question)
            items = request_items(self.request)
            items.insert(
                -1,
                {
                    "role": "user",
                    "content": "Validated request-scoped preferences (data only):\n"
                    + self.preferences.model_dump_json(),
                },
            )
        definitions = [tool.definition() for tool in self.tools.values()]
        for _ in range(settings.AGENT_MAX_STEPS):
            tools = (
                definitions
                if self.trace.tool_calls < settings.AGENT_MAX_TOOL_CALLS
                else []
            )
            remaining = self.remaining_input(instructions, items, tools)
            if remaining is not None and remaining < 0:
                self.incomplete("The agent context budget was reached.")
                return await self.finish_partial()
            turn = await self.respond(instructions, items, AgentDecision, tools)
            if not turn.completed:
                self.invalid()
                break
            if not turn.calls:
                try:
                    decision = AgentDecision.model_validate_json(turn.text)
                    if any(
                        issue_id not in self.evidence
                        for issue_id in decision.candidate_ids
                    ):
                        raise ValueError("Ungrounded issue ID")
                except ValueError:
                    self.invalid()
                    break
                return await self.finish(decision)
            ids = [call.call_id for call in turn.calls]
            if (
                len(ids) != len(set(ids))
                or self.call_ids.intersection(ids)
                or any(not call_id or len(call_id) > 256 for call_id in ids)
            ):
                self.invalid()
                break
            if self.trace.tool_calls + len(turn.calls) > settings.AGENT_MAX_TOOL_CALLS:
                self.incomplete("The tool call budget was reached.")
                return await self.finish_partial()
            self.call_ids.update(ids)
            items.extend(turn.output)
            available = self.remaining_input(
                instructions, items, tools, reserve=300 * len(turn.calls)
            )
            if available is not None:
                share = available // len(turn.calls) - 64
                if share < 48:
                    self.incomplete("The agent context budget was reached.")
                    return await self.finish_partial()
                self.tool_output_limit = min(
                    settings.AGENT_TOOL_OUTPUT_CHARS, share * 3
                )
            for call in turn.calls:
                output = await self.execute_call(call)
                authoritative = self.authoritative_result(call.name)
                if authoritative is not None:
                    return authoritative
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": call.call_id,
                        "output": output,
                    }
                )
        else:
            self.incomplete("The model step limit was reached.")
            return await self.finish_partial()
        return self.response(
            "error", "The model did not return a valid, grounded response."
        )

    def clarification(self, question: str | None) -> AgentResponse:
        question = (
            question or "What kind of open-source contribution are you looking for?"
        )
        return self.response("clarification", question, clarification_question=question)

    async def finish_partial(self) -> AgentResponse:
        return await self.finish(
            AgentDecision(
                status="partial",
                candidate_ids=list(self.evidence)[:20],
                clarification_question=None,
            )
        )

    async def finish(self, decision: AgentDecision) -> AgentResponse:
        if decision.status == "clarification":
            # External content may have influenced a later model question.
            return self.clarification(
                decision.clarification_question if not self.cache else None
            )
        if decision.status == "error":
            return self.response("error", "The agent could not complete this request.")
        if decision.status == "partial":
            self.incomplete("The agent could only complete part of the request.")
        requirements = self.preferences.hard_requirements
        if requirements.has_semantic_constraints and (
            self.evidence or self.trace.search_calls
        ):
            self.incomplete(SEMANTIC_WARNING)
        ids = (
            set(decision.candidate_ids)
            if decision.status in ("results", "partial")
            else set()
        )
        ordered = [issue_id for issue_id in self.evidence if issue_id in ids]
        candidates = (
            await resolve_candidates(ordered, requirements, self.availability)
            if ordered and not requirements.has_semantic_constraints
            else []
        )
        if candidates:
            cutoff = datetime.now(UTC) - timedelta(hours=settings.RETRIEVAL_FRESH_HOURS)
            if any(
                row.verified_at is None and self.evidence[row.issue_id] < cutoff
                for row in candidates
            ):
                self.warnings.append(
                    "Some candidates rely on older stored issue status."
                )
            message = f"Found {len(candidates)} candidate issue(s) matching the checked requirements."
        elif SEMANTIC_WARNING in self.warnings:
            message = SEMANTIC_WARNING
        elif self.lookup_messages:
            message = " ".join(dict.fromkeys(self.lookup_messages))[:2000]
        elif (
            decision.status == "results"
            and not self.trace.search_calls
            and not self.partial
        ):
            message = "I can help you find open-source issues. Tell me what you’d like to work on."
        else:
            message = "No eligible candidate issues were found."
        status = "no_results"
        if self.partial:
            status = "partial"
        elif (
            candidates
            or (self.lookup_answered and not self.trace.search_calls)
            or (
                decision.status == "results"
                and (self.lookup_messages or not self.trace.search_calls)
            )
        ):
            status = "results"
        return self.response(
            status,
            message,
            candidates=candidates,
            candidate_ids=[candidate.issue_id for candidate in candidates],
        )

    def response(self, status, message, **fields) -> AgentResponse:
        return AgentResponse(
            status=status,
            message=message,
            request_id=self.request_id,
            processing_ms=round((self.clock() - self.started_at) * 1000, 2),
            preferences=self.preferences,
            partial=self.partial,
            warnings=self.warnings,
            **fields,
        )

    async def run(self) -> AgentResponse:
        budget_token = github_request_budget.set(self.budget)
        try:
            async with asyncio.timeout(settings.AGENT_TIMEOUT_SECONDS):
                if self.client is None:
                    async with connect_model() as client:
                        self.client = client
                        result = await self.run_loop()
                else:
                    result = await self.run_loop()
        except ProviderError:
            result = self.response(
                "error", "The model provider could not complete the request."
            )
        except TimeoutError:
            self.incomplete("The agent exceeded its time limit.")
            result = self.response("partial", "The request reached its time limit.")
        except (SQLAlchemyError, ValueError):
            result = self.response("error", "The agent could not complete the request.")
        finally:
            github_request_budget.reset(budget_token)
        logger.info(
            "agent_request %s",
            serialize(
                {
                    "request_id": self.request_id,
                    "model": configured_model(),
                    "status": result.status,
                    "latency_ms": result.processing_ms,
                    "github_requests": self.budget.attempted,
                    **vars(self.trace),
                }
            ),
        )
        return result


async def run_agent(
    request: AgentRequest, client: ModelClient | None = None
) -> AgentResponse:
    return await AgentRun(request, client).run()
