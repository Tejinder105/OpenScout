import asyncio
import json

import httpx
from pydantic import BaseModel

from app.config import settings
from app.services.agent.provider import (
    ModelTurn,
    ProviderError,
    ToolCall,
    consume_llm_request,
    strict_schema,
)

GEMINI_API_URL = "https://generativelanguage.googleapis.com/v1beta/"


def gemini_history(items: list[dict]) -> list[dict]:
    history = []
    names = {}
    for item in items:
        kind = item.get("type")
        if kind == "function_call_output":
            call_id = item["call_id"]
            if call_id not in names:
                raise ProviderError("Gemini tool result has no matching call")
            history.append(
                {
                    "type": "function_result",
                    "name": names[call_id],
                    "call_id": call_id,
                    "result": [{"type": "text", "text": item["output"]}],
                }
            )
        elif kind in {"function_call", "thought", "model_output"}:
            if kind == "function_call":
                names[item["id"]] = item["name"]
            # Retain opaque thought and function signatures exactly for stateless replay.
            history.append(item)
        elif kind is None and item.get("role") in {"user", "assistant"}:
            history.append(
                {
                    "type": "user_input" if item["role"] == "user" else "model_output",
                    "content": [{"type": "text", "text": item["content"]}],
                }
            )
        else:
            raise ProviderError("Unsupported Gemini conversation item")
    return history


def parse_turn(body: dict) -> ModelTurn:
    steps = body.get("steps", [])
    chunks = []
    calls = []
    status = body["status"]
    completed = status in {"completed", "requires_action"}
    for step in steps:
        match step["type"]:
            case "function_call":
                name, call_id, arguments = step["name"], step["id"], step["arguments"]
                if (
                    not isinstance(name, str)
                    or not isinstance(call_id, str)
                    or not isinstance(arguments, dict)
                ):
                    raise ProviderError("Invalid Gemini function call")
                calls.append(
                    ToolCall(name, json.dumps(arguments, ensure_ascii=False), call_id)
                )
            case "model_output":
                chunks.extend(
                    content["text"]
                    for content in step["content"]
                    if content["type"] == "text"
                )
            case "thought":
                pass
            case _:
                completed = False
    usage = body.get("usage") or {}
    return ModelTurn(
        text="".join(chunks),
        calls=calls,
        output=steps,
        completed=completed and (status != "requires_action" or bool(calls)),
        input_tokens=usage.get("total_input_tokens"),
        output_tokens=usage.get("total_output_tokens"),
    )


class GeminiClient:
    def __init__(self, client: httpx.AsyncClient):
        self.client = client

    @staticmethod
    def connect() -> httpx.AsyncClient:
        key = settings.GEMINI_API_KEY.get_secret_value()
        if not key:
            raise ProviderError("Gemini is not configured")
        return httpx.AsyncClient(
            base_url=GEMINI_API_URL,
            headers={"x-goog-api-key": key},
            timeout=min(25, settings.AGENT_TIMEOUT_SECONDS),
        )

    async def respond(
        self,
        instructions: str,
        items: list[dict],
        schema: type[BaseModel],
        tools: list[dict],
    ) -> ModelTurn:
        payload = {
            "model": settings.GEMINI_MODEL,
            "system_instruction": instructions,
            "input": gemini_history(items),
            "store": False,
            "generation_config": {
                "max_output_tokens": settings.AGENT_MAX_OUTPUT_TOKENS
            },
            "response_format": {
                "type": "text",
                "mime_type": "application/json",
                "schema": strict_schema(schema),
            },
        }
        if tools:
            payload["tools"] = [
                {
                    field: definition[field]
                    for field in ("type", "name", "description", "parameters")
                }
                for definition in tools
            ]

        try:
            consume_llm_request()
            response = await self.client.post("interactions", json=payload)
            if (
                response.status_code in (502, 503, 504)
                and "retry-after" not in response.headers
            ):
                await asyncio.sleep(0.5)
                consume_llm_request()
                response = await self.client.post("interactions", json=payload)
            response.raise_for_status()
            return parse_turn(response.json())
        except httpx.HTTPStatusError as exc:
            raise ProviderError(
                f"Gemini request failed (HTTP {exc.response.status_code})"
            ) from None
        except httpx.RequestError:
            raise ProviderError("Gemini request failed") from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ProviderError("Gemini returned an invalid interaction") from None
