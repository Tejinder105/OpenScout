from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Protocol

from openai import APIConnectionError, APIError, APIStatusError, AsyncOpenAI
from pydantic import BaseModel

from app.config import settings
from app.telemetry import current_telemetry


class ProviderError(RuntimeError):
    pass


class RetryableProviderError(ProviderError):
    pass


def consume_llm_request() -> None:
    telemetry = current_telemetry.get()
    if telemetry is not None:
        if telemetry.llm_requests >= settings.AGENT_MAX_LLM_REQUESTS:
            raise ProviderError("Shared model request budget exhausted")
        telemetry.llm_requests += 1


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
    def __init__(
        self,
        client: AsyncOpenAI,
        *,
        model: str | None = None,
        max_output_tokens: int | None = None,
    ):
        self.client = client
        self.model = model or settings.AGENT_MODEL
        self.max_output_tokens = max_output_tokens or settings.AGENT_MAX_OUTPUT_TOKENS

    @staticmethod
    def connect(*, max_retries: int = 0) -> AsyncOpenAI:
        key = settings.OPENROUTER_API_KEY.get_secret_value()
        if not key:
            raise ProviderError("OpenRouter is not configured")
        return AsyncOpenAI(
            api_key=key,
            base_url=settings.OPENROUTER_BASE_URL,
            max_retries=max_retries,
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
            consume_llm_request()
            response = await self.client.responses.create(
                model=self.model,
                instructions=instructions,
                input=items,
                tools=tools,
                store=False,
                max_output_tokens=self.max_output_tokens,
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
        except APIConnectionError:
            raise RetryableProviderError("OpenRouter connection failed") from None
        except APIStatusError as exc:
            if exc.status_code >= 500 and "retry-after" not in exc.response.headers:
                raise RetryableProviderError(
                    f"OpenRouter request failed (HTTP {exc.status_code})"
                ) from None
            raise ProviderError(
                f"OpenRouter request failed (HTTP {exc.status_code})"
            ) from None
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


def configured_model() -> str:
    return (
        settings.GEMINI_MODEL
        if settings.AGENT_PROVIDER == "gemini"
        else settings.AGENT_MODEL
    )


def provider_key_configured() -> bool:
    key = (
        settings.GEMINI_API_KEY
        if settings.AGENT_PROVIDER == "gemini"
        else settings.OPENROUTER_API_KEY
    )
    return bool(key.get_secret_value())


@asynccontextmanager
async def connect_model() -> AsyncIterator[ModelClient]:
    if settings.AGENT_PROVIDER == "gemini":
        from app.services.agent.gemini import GeminiClient

        async with GeminiClient.connect() as client:
            yield GeminiClient(client)
    else:
        async with OpenRouterClient.connect() as sdk:
            yield OpenRouterClient(sdk)
