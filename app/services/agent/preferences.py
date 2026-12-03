from collections.abc import Awaitable, Callable

from pydantic import ValidationError

from app.schemas.agent import AgentRequest, PreferenceExtraction
from app.services.agent.prompts import EXTRACT_PREFERENCES
from app.services.agent.provider import ModelTurn, ProviderError


def request_items(request: AgentRequest) -> list[dict]:
    items = [message.model_dump() for message in request.conversation]
    if request.github_username:
        items.append(
            {"role": "user", "content": f"GitHub username: {request.github_username}"}
        )
    items.append({"role": "user", "content": request.message})
    return items


async def extract_preferences(
    request: AgentRequest,
    respond: Callable[..., Awaitable[ModelTurn]],
    on_invalid: Callable[[], None],
) -> PreferenceExtraction:
    items = request_items(request)
    for attempt in range(2):
        instructions = EXTRACT_PREFERENCES
        if attempt:
            instructions += "\nThe previous output was incomplete or invalid. Return the complete schema."
        turn = await respond(instructions, items, PreferenceExtraction, [])
        if turn.completed and not turn.calls:
            try:
                return PreferenceExtraction.model_validate_json(turn.text)
            except ValidationError:
                pass
        on_invalid()
    raise ProviderError("Preference extraction returned invalid data")
