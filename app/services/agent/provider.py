from dataclasses import dataclass, field
from typing import Protocol

from openai import APIError, AsyncOpenAI
from pydantic import BaseModel

from app.config import settings


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: str
    call_id: str


@dataclass
class ModelTurn:
    text: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    output: list[dict] = field(default_factory=list)
    completed: bool = True
    input_tokens: int | None = None
    output_tokens: int | None = None


class ModelClient(Protocol):
    async def respond(
        self,
        instructions: str,
        items: list[dict],
        schema: type[BaseModel],
        tools: list[dict],
    ) -> ModelTurn: ...


def strict_schema(model: type[BaseModel]) -> dict:
    def normalize(node: dict) -> None:
        for key in (
            "title",
            "default",
            "minLength",
            "maxLength",
            "pattern",
            "minItems",
            "maxItems",
            "minimum",
            "maximum",
        ):
            node.pop(key, None)
        if "properties" in node:
            node["additionalProperties"] = False
            node["required"] = list(node["properties"])
        for key in ("properties", "$defs"):
            for child in node.get(key, {}).values():
                normalize(child)
        if "items" in node:
            normalize(node["items"])
        for child in node.get("anyOf", []):
            normalize(child)

    schema = model.model_json_schema()
    normalize(schema)
    return schema


class OpenRouterClient:
    def __init__(self, client: AsyncOpenAI):
        self.client = client

    @staticmethod
    def connect() -> AsyncOpenAI:
        key = settings.OPENROUTER_API_KEY.get_secret_value()
        if not key:
            raise ProviderError("OpenRouter is not configured")
        return AsyncOpenAI(
            api_key=key,
            base_url=settings.OPENROUTER_BASE_URL,
            max_retries=1,
            timeout=min(25, settings.AGENT_TIMEOUT_SECONDS),
        )

    async def respond(
        self,
        instructions: str,
        items: list[dict],
        schema: type[BaseModel],
        tools: list[dict],
    ) -> ModelTurn:
        try:
            response = await self.client.responses.create(
                model=settings.AGENT_MODEL,
                instructions=instructions,
                input=items,
                tools=tools,
                parallel_tool_calls=False,
                store=False,
                max_output_tokens=settings.AGENT_MAX_OUTPUT_TOKENS,
                text={
                    "format": {
                        "type": "json_schema",
                        "name": schema.__name__,
                        "strict": True,
                        "schema": strict_schema(schema),
                    }
                },
                extra_body={"provider": {"require_parameters": True}},
            )
        except APIError:
            raise ProviderError("OpenRouter request failed") from None

        items = [
            item.model_dump(mode="json", exclude_none=True) for item in response.output
        ]
        completed = response.status == "completed"
        unsupported = any(
            item["type"] not in {"message", "function_call", "reasoning"}
            for item in items
        )
        return ModelTurn(
            text=response.output_text,
            calls=[
                ToolCall(item["name"], item["arguments"], item["call_id"])
                for item in items
                if item["type"] == "function_call"
            ],
            output=items,
            completed=completed and not unsupported,
            input_tokens=response.usage.input_tokens if response.usage else None,
            output_tokens=response.usage.output_tokens if response.usage else None,
        )
