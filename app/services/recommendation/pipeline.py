import asyncio
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.config import settings
from app.database.connection import AsyncSessionLocal
from app.database.feedback import record_exposure
from app.database.memory import get_profile
from app.database.repository import mark_issues_accessed
from app.database.retrieval import fetch_candidates
from app.schemas.agent import DeveloperPreferences, HardRequirements
from app.schemas.issue import IssueResponse, RepositoryData
from app.schemas.memory import MemoryExtraction, PreferenceUpdate, ProfilePreferences
from app.schemas.recommendation import (
    RankingMethod,
    Recommendation,
    RecommendationResponse,
)
from app.schemas.recommendation_request import RecommendationRequest
from app.schemas.retrieval import (
    ConstrainedRetrievalRequest,
    RetrievalRepository,
    RetrievedIssue,
)
from app.services.agent.provider import ModelClient, OpenRouterClient, ProviderError
from app.services.agent.tools import SearchArgs, SearchCandidate, constrained_request
from app.services.github import (
    GitHubBudgetExceeded,
    GitHubClient,
    GitHubRateLimitError,
    GitHubRequestBudget,
    github_request_budget,
)
from app.services.memory.context import EXTRACT_MEMORY, ContextTooLarge, build_context
from app.services.memory.merge import (
    HARD_FIELDS,
    agent_preferences,
    effective_profile,
    supported,
)
from app.services.memory.privacy import redact
from app.services.recommendation.reranker import ModelBudget, rerank
from app.services.recommendation.scoring import (
    eligible,
    explain,
    rank_scores,
    weighted_score,
)
from app.services.recommendation.verification import (
    issue_hash,
    verify_candidate,
)
from app.services.retrieval import retrieve_issues

logger = logging.getLogger(__name__)

STRICT_CLAUSE = re.compile(
    r"\b(?:only|exclusively|must(?:\s+not)?|exclude|avoid|without|no|never|don['’]t|do not|require[sd]?|except|at least)\b",
    re.IGNORECASE,
)
IMPLICIT_PROFILE = re.compile(
    r"\b(?:I know|I use|I(?:'m| am) (?:new|experienced|learning)|I want to learn|my (?:skills|experience))\b",
    re.IGNORECASE,
)
DIFFICULTY_PREFERENCE = re.compile(
    r"\b(beginner|intermediate|advanced)(?:[- ](?:friendly|level)|\s+(?:issues?|tasks?|contributions?))\b",
    re.IGNORECASE,
)
SEARCH_FILLER = {
    "find",
    "show",
    "please",
    "recommend",
    "suggest",
    "issue",
    "issues",
    "for",
    "with",
    "contribution",
    "contributions",
    "beginner",
    "friendly",
    "project",
    "projects",
    "want",
    "learn",
    "open",
    "source",
    "good",
    "first",
    "some",
    "personalized",
    "and",
    "or",
    "the",
    "in",
    "is",
    "at",
    "to",
    "using",
    "involving",
    "about",
    "work",
}


class UnresolvedRestrictions(ValueError):
    pass


@dataclass
class Metrics:
    retrieved: int = 0
    rejected_by_constraints: int = 0
    reranked: int = 0
    ranking_ms: float = 0
    verification_requests: int = 0
    verification_cache_hits: int = 0
    verification_rejections: int = 0
    verification_statuses: dict[str, int] = field(default_factory=dict)


def retrieval_request(query: str, profile: DeveloperPreferences, allow_discovery: bool):
    themes = list(
        dict.fromkeys(
            profile.areas_of_interest
            + profile.desired_contribution_skills
            + profile.preferred_contribution_types
            + profile.technical_skills
            + profile.frameworks_and_tools
            + profile.programming_languages
        )
    )[:6]
    themes = [redact(theme) for theme in themes]
    intent = query[:800]
    combined = (
        intent + ("\nDeveloper topics: " + ", ".join(themes) if themes else "")
    )[:1000]
    words = re.findall(
        r"[A-Za-z0-9][A-Za-z0-9_+#.-]{1,39}", f"{intent} {' '.join(themes)}".lower()
    )
    terms = [
        term.strip(".-") for term in words if term.strip(".-") not in SEARCH_FILLER
    ]
    terms = list(dict.fromkeys(term for term in terms if len(term) > 1))
    request = constrained_request(profile.hard_requirements, SearchArgs(query=combined))
    return request.model_copy(
        update={
            "limit": min(
                settings.RECOMMENDATION_RETRIEVAL_LIMIT, settings.RETRIEVAL_MAX_LIMIT
            ),
            "allow_github_discovery": allow_discovery,
            "for_recommendations": True,
            "keyword_query": " OR ".join(f'"{term}"' for term in terms[:10]) or None,
            "discovery_keywords": terms[:3],
        }
    )


def deduplicate(rows: list[RetrievedIssue]) -> list[RetrievedIssue]:
    by_id = {}
    for row in rows:
        by_id.setdefault(row.issue.id, row)
    return list(by_id.values())


def preliminarily_select(
    candidates: list[tuple[int, RetrievedIssue]], limit: int
) -> list[tuple[int, RetrievedIssue]]:
    selected = candidates[:limit]
    if limit < 4 or any(
        row.keyword_rank is not None and row.semantic_similarity is None
        for _, row in selected
    ):
        return selected
    # Keep one strong keyword-only match when high semantic overlap filled the shortlist.
    keyword_only = [
        item
        for item in candidates[limit:]
        if item[1].keyword_rank is not None and item[1].semantic_similarity is None
    ]
    if keyword_only:
        best = max(keyword_only, key=lambda item: (item[1].keyword_rank, -item[0]))
        selected[-1] = best
    return selected


async def reuse_candidates(
    request, previous: dict[int, SearchCandidate]
) -> list[RetrievedIssue]:
    if not previous:
        return []
    ids = list(previous)[: request.limit]
    async with AsyncSessionLocal.begin() as session:
        rows = await fetch_candidates(session, request, ids)
        await mark_issues_accessed(session, list(rows))
        return [
            RetrievedIssue(
                issue=IssueResponse.model_validate(rows[issue_id][0]),
                repository=RetrievalRepository.model_validate(
                    rows[issue_id][1], from_attributes=True
                ),
                synced_at=rows[issue_id][0].synced_at,
                semantic_similarity=previous[issue_id].semantic_similarity,
                keyword_rank=previous[issue_id].keyword_rank,
                combined_score=previous[issue_id].combined_score,
            )
            for issue_id in ids
            if issue_id in rows
        ]


async def retrieve_candidates(
    request: ConstrainedRetrievalRequest,
    hard: HardRequirements,
    previous,
    target: int,
    reserve: int,
    budget: GitHubRequestBudget,
):
    saved = await reuse_candidates(request, previous)
    if sum(eligible(row, hard) for row in saved) >= target:
        return saved, None
    # Discovery can use the shared budget except for a reservation for the verification stage.
    reserved = min(reserve, budget.remaining)
    budget.remaining -= reserved
    try:
        retrieved = await retrieve_issues(
            request.model_copy(
                update={
                    "allow_github_discovery": request.allow_github_discovery
                    and budget.remaining > 0,
                }
            )
        )
    finally:
        budget.remaining += reserved
    return deduplicate(retrieved.results + saved)[
        : request.limit
    ], retrieved.diagnostics.partial_reason


async def resolve_query_preferences(
    query: str,
    explicit: list[PreferenceUpdate],
    profile: ProfilePreferences,
    client: ModelClient | None,
    budget: ModelBudget,
    *,
    extract: bool,
    approved: list[PreferenceUpdate],
) -> ProfilePreferences:
    strict = bool(STRICT_CLAUSE.search(query))
    covered = [
        update
        for update in approved + explicit
        if update.field in HARD_FIELDS
        and update.operation in {"ADD", "REPLACE"}
        and update.evidence
        and supported(update, query, [])
    ]
    inferred = []
    if extract and client is not None and (strict or IMPLICIT_PROFILE.search(query)):
        instructions = EXTRACT_MEMORY + (
            "\nThis API is read-only. Use temporary scope for every operation. "
            "Extract every explicit restriction, including exclusions. "
            "Use required_conditions for strict restrictions that cannot be represented otherwise."
        )
        try:
            context = build_context(profile, query, instructions=instructions)
            turn = await budget.respond(
                client, instructions, context.items, MemoryExtraction, []
            )
            if not turn.completed or turn.calls:
                raise ValueError("Incomplete preference extraction")
            proposal = MemoryExtraction.model_validate_json(turn.text)
            if proposal.clarification_question or any(
                update.clarification_required for update in proposal.updates
            ):
                raise UnresolvedRestrictions
            inferred = [
                update
                for update in proposal.updates
                if update.scope == "temporary" and supported(update, query, [])
            ]
            if len(inferred) != len(proposal.updates) and strict:
                raise UnresolvedRestrictions
        except UnresolvedRestrictions:
            raise
        except (ProviderError, ContextTooLarge, ValueError, TimeoutError):
            if strict and not covered:
                raise UnresolvedRestrictions from None
    if strict:
        evidence = [
            update.evidence.casefold()
            for update in covered + inferred
            if update.evidence
            and update.field in HARD_FIELDS
            and update.operation in {"ADD", "REPLACE"}
        ]
        # Split sentences, not identifiers such as .NET or repository names.
        for clause in re.split(r"[.!?](?=\s|$)|[;\n]", query):
            match = STRICT_CLAUSE.search(clause)
            if match and not any(
                clause[match.start() :].strip(" ,").casefold() in item
                for item in evidence
            ):
                raise UnresolvedRestrictions
    effective = effective_profile(effective_profile(profile, inferred), explicit)
    difficulty = DIFFICULTY_PREFERENCE.search(query)
    if difficulty and not any(
        operation.field == "preferred_difficulty"
        for operation in approved + inferred + explicit
    ):
        effective = effective.model_copy(
            update={"preferred_difficulty": difficulty[1].lower()}
        )
    return effective


def ranking_key(score: float, rank: int, issue_id: int) -> tuple:
    return (-score, rank, issue_id)


async def recommend(
    user_id: UUID,
    request: RecommendationRequest,
    *,
    profile: ProfilePreferences | None = None,
    previous: dict[int, SearchCandidate] | None = None,
    approved: list[PreferenceUpdate] | None = None,
    source_query: str | None = None,
    deadline: float | None = None,
    request_id: str | None = None,
    model: ModelClient | None = None,
    save_exposure: bool = False,
) -> RecommendationResponse:
    clock = asyncio.get_running_loop().time
    started = clock()
    deadline = min(
        deadline if deadline is not None else float("inf"),
        started + settings.RECOMMENDATION_TIMEOUT_SECONDS,
        started + settings.AGENT_TIMEOUT_SECONDS,
    )
    request_id = request_id or str(uuid4())
    results = []
    limitations = []
    method: RankingMethod = "hybrid_retrieval"
    metrics = Metrics()
    model_budget = ModelBudget()
    github_budget = github_request_budget.get() or GitHubRequestBudget(
        settings.AGENT_MAX_GITHUB_REQUESTS
    )
    budget_token = github_request_budget.set(github_budget)
    extract = profile is None
    profile_version = None
    verification_limit = max(request.limit, settings.VERIFICATION_MAX_CANDIDATES)

    preliminary = []
    checks = {}
    evaluations = {}

    async def run(client: ModelClient | None):
        nonlocal evaluations, profile, profile_version
        if profile is None:
            async with AsyncSessionLocal() as session:
                stored = await get_profile(session, user_id)
                profile_version = stored.profile_version
                profile = ProfilePreferences.model_validate(stored)
        query = redact(request.query)
        try:
            effective = await resolve_query_preferences(
                redact(source_query) if source_query is not None else query,
                request.temporary_preferences,
                profile,
                client,
                model_budget,
                extract=extract,
                approved=approved or [],
            )
        except UnresolvedRestrictions:
            limitations.append(
                "Explicit restrictions could not be resolved from this request. Supply them as temporary search preferences with the relevant excerpt."
            )
            return
        developer = agent_preferences(effective)
        hard = developer.hard_requirements
        retrieval = retrieval_request(query, developer, request.allow_github_discovery)
        if settings.FEEDBACK_PERSONALIZATION_ENABLED:
            retrieval = retrieval.model_copy(update={"feedback_user_id": user_id})
        candidates, reason = await retrieve_candidates(
            retrieval,
            hard,
            previous or {},
            min(
                retrieval.limit,
                max(request.limit, settings.RETRIEVAL_MIN_LOCAL_CANDIDATES),
            ),
            verification_limit + min(request.limit, 4),
            github_budget,
        )
        if reason:
            limitations.append(f"Candidate retrieval was limited ({reason}).")
        metrics.retrieved = len(candidates)
        eligible_candidates = [
            (rank, row) for rank, row in enumerate(candidates, 1) if eligible(row, hard)
        ]
        metrics.rejected_by_constraints = len(candidates) - len(eligible_candidates)
        if hard.has_semantic_constraints:
            limitations.append(
                "Strict semantic restrictions require explicit supporting issue labels."
            )
        if not eligible_candidates:
            limitations.append("No eligible candidates were found.")
            return
        shortlist = preliminarily_select(eligible_candidates, verification_limit)
        target = (
            min(
                request.limit + max(1, request.limit // 2),
                settings.RERANK_CANDIDATE_LIMIT,
            )
            if client is not None
            else request.limit
        )
        remaining = max(0.0, deadline - clock())
        verification_deadline = deadline - (
            remaining * 0.55 if client is not None else min(0.25, remaining * 0.1)
        )
        try:
            async with (
                asyncio.timeout_at(verification_deadline),
                GitHubClient() as github,
            ):
                for rank, candidate in shortlist:
                    before = github_budget.attempted
                    try:
                        availability, latest = await verify_candidate(github, candidate)
                    except (GitHubBudgetExceeded, GitHubRateLimitError) as exc:
                        limitations.append(
                            "GitHub rate limited verification."
                            if isinstance(exc, GitHubRateLimitError)
                            else "The shared GitHub request budget was exhausted."
                        )
                        break
                    finally:
                        metrics.verification_requests += (
                            github_budget.attempted - before
                        )
                    metrics.verification_cache_hits += availability.source == "cache"
                    metrics.verification_statuses[availability.status] = (
                        metrics.verification_statuses.get(availability.status, 0) + 1
                    )
                    if (
                        availability.status != "verified_open_unassigned"
                        or not eligible(latest, hard)
                    ):
                        metrics.verification_rejections += 1
                        continue
                    preliminary.append((rank, latest))
                    checks[latest.issue.id] = availability
                    if len(preliminary) >= target:
                        break
        except TimeoutError:
            limitations.append("The verification stage reached its deadline.")
        if len(preliminary) < request.limit:
            limitations.append(
                "The verification stage returned fewer eligible issues than requested."
            )
        if not preliminary:
            return
        ranking_start = clock()
        if client is not None:
            # Verification is complete. Reserve a small margin to assemble the response.
            ranking_deadline = deadline - min(0.25, max(0, deadline - clock()) * 0.1)
            evaluations = await rerank(
                client,
                model_budget,
                query,
                developer,
                preliminary,
                deadline=ranking_deadline,
                result_limit=request.limit,
            )
            if clock() >= ranking_deadline and len(evaluations) < len(preliminary):
                limitations.append("Personalized ranking reached its time budget.")
        metrics.ranking_ms = round((clock() - ranking_start) * 1000, 2)
        metrics.reranked = len(evaluations)

    def assemble_results():
        nonlocal method
        if not preliminary:
            return
        now = datetime.now(UTC)
        if evaluations:
            method = "personalized_llm"
            if len(evaluations) < len(preliminary):
                limitations.append(
                    "Some candidates did not receive a valid personalized evaluation."
                )
            ranked = []
            for rank, candidate in preliminary:
                evaluation = evaluations.get(candidate.issue.id)
                if evaluation is None:
                    continue
                if evaluation.potential_hard_constraint_conflicts:
                    metrics.rejected_by_constraints += 1
                    continue
                scores, uncertainty = rank_scores(candidate, evaluation, now)
                ranked.append(
                    (
                        weighted_score(scores),
                        rank,
                        candidate,
                        scores,
                        explain(evaluation, uncertainty),
                    )
                )
            ranked.sort(key=lambda row: ranking_key(row[0], row[1], row[2].issue.id))
        else:
            limitations.append(
                "Personalized ranking was unavailable. Results use the hybrid retrieval order."
            )
            ranked = [
                (None, rank, candidate, None, None)
                for rank, candidate in sorted(preliminary, key=lambda item: item[0])
            ]

        for score, rank, latest, scores, explanation in ranked[: request.limit]:
            availability = checks[latest.issue.id]
            evaluation = evaluations.get(latest.issue.id)
            results.append(
                Recommendation(
                    issue_id=latest.issue.id,
                    issue_content_hash=issue_hash(latest.issue),
                    number=latest.issue.number,
                    title=latest.issue.title,
                    url=latest.issue.html_url,
                    repository=RepositoryData.model_validate(
                        latest.repository.model_dump()
                    ),
                    labels=latest.issue.labels,
                    overall_match_score=score,
                    scores=scores,
                    explanation=explanation,
                    matching_skills=evaluation.matching_skills if evaluation else [],
                    potential_missing_skills=evaluation.potential_missing_skills
                    if evaluation
                    else [],
                    learning_opportunities=evaluation.learning_opportunities
                    if evaluation
                    else [],
                    estimated_difficulty=evaluation.estimated_difficulty
                    if evaluation
                    else "unknown",
                    availability=availability,
                    ranking_method=method,
                    hybrid_rank=rank,
                    rrf_score=latest.combined_score,
                )
            )
        if len(results) < request.limit and len(preliminary) >= request.limit:
            limitations.append(
                "Too few verified issues had an eligible personalized evaluation."
            )

    try:
        async with asyncio.timeout_at(deadline):
            if model is not None:
                await run(model)
            elif settings.OPENROUTER_API_KEY.get_secret_value():
                async with OpenRouterClient.connect(max_retries=0) as sdk:
                    await run(
                        OpenRouterClient(
                            sdk,
                            model=settings.RERANK_MODEL,
                            max_output_tokens=settings.RERANK_MAX_OUTPUT_TOKENS,
                        )
                    )
            else:
                await run(None)
    except TimeoutError:
        limitations.append("The recommendation request reached its shared deadline.")
    finally:
        github_request_budget.reset(budget_token)
        assemble_results()
        elapsed = round((clock() - started) * 1000, 2)
        logger.info(
            "recommendation_request %s",
            {
                "request_id": request_id,
                "total_ms": elapsed,
                **vars(metrics),
                "llm": vars(model_budget),
                "verified": len(results),
                "fallback": method == "hybrid_retrieval" and metrics.retrieved > 0,
            },
        )
    response = RecommendationResponse(
        request_id=request_id,
        recommendations=results,
        ranking_method=method,
        partial=len(results) < request.limit or bool(limitations),
        limitations=list(dict.fromkeys(limitations)),
        processing_ms=elapsed,
    )
    if save_exposure and profile_version is not None:
        async with AsyncSessionLocal.begin() as session:
            response = await record_exposure(
                session, user_id, response, profile_version
            )
    return response
