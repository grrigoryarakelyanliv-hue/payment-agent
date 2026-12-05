"""Адаптеры LLM с tool-calling. Один интерфейс для агента, провайдер выбирается в .env.

- anthropic: Claude через официальный SDK `anthropic`.
- openai:    любой OpenAI-совместимый Chat Completions API (GPT, Gemini через OpenAI-совместимый
             эндпоинт, OpenRouter и т.п.) — задаётся LLM_BASE_URL.

Каждый экземпляр хранит историю одного диалога в родном формате провайдера.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class LLMReply:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    refused: bool = False


class LLM(Protocol):
    def add_user(self, text: str) -> None: ...
    def add_tool_results(self, results: list[tuple[str, str, bool]]) -> None: ...
    async def complete(self) -> LLMReply: ...


# ---------------------------------------------------------------- Claude
class AnthropicLLM:
    def __init__(self, *, api_key: str, model: str, system: str, tools: list[dict],
                 timeout: float, effort: str = "medium", fallbacks: bool = True):
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.AsyncAnthropic(api_key=api_key or None, timeout=timeout, max_retries=2)
        self.model = model
        self.system = system
        self.tools = [
            {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
            for t in tools
        ]
        self.effort = effort
        self.fallbacks = fallbacks
        self.messages: list[dict[str, Any]] = []

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_tool_results(self, results: list[tuple[str, str, bool]]) -> None:
        # Все результаты одного шага — одним user-сообщением.
        self.messages.append({
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": tid, "content": content, "is_error": is_err}
                for tid, content, is_err in results
            ],
        })

    async def complete(self) -> LLMReply:
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=8000,
            system=self.system,
            messages=self.messages,
            tools=self.tools,
            output_config={"effort": self.effort},
        )
        if self.fallbacks:
            resp = await self.client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs
            )
        else:
            resp = await self.client.messages.create(**kwargs)
        # Возвращаем content целиком (thinking/fallback-блоки должны сохраниться в истории).
        self.messages.append({"role": "assistant", "content": resp.content})
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        calls = [ToolCall(b.id, b.name, dict(b.input or {}))
                 for b in resp.content if b.type == "tool_use"]
        return LLMReply(text=text, tool_calls=calls, refused=resp.stop_reason == "refusal")


# ---------------------------------------------------------------- OpenAI-совместимые
def _plain_schema(schema: Any) -> Any:
    """Убрать поля JSON Schema, которые не принимают некоторые провайдеры (Gemini)."""
    if isinstance(schema, dict):
        out = {k: _plain_schema(v) for k, v in schema.items() if k not in ("additionalProperties", "$schema")}
        if out.get("type") == "object" and not out.get("properties"):
            out.pop("properties", None)
        return out
    if isinstance(schema, list):
        return [_plain_schema(x) for x in schema]
    return schema


class OpenAICompatLLM:
    def __init__(self, *, api_key: str, model: str, system: str, tools: list[dict],
                 timeout: float, base_url: str = ""):
        from openai import AsyncOpenAI

        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url or None, timeout=timeout)
        self.model = model
        # Gemini (OpenAI-совместимый режим) поддерживает урезанный JSON Schema — убираем лишнее.
        self.tools = [{"type": "function", "function": {**t, "parameters": _plain_schema(t["parameters"])}}
                      for t in tools]
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system}]

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def add_tool_results(self, results: list[tuple[str, str, bool]]) -> None:
        for tid, content, is_err in results:
            self.messages.append({
                "role": "tool", "tool_call_id": tid,
                "content": ("ОШИБКА: " + content) if is_err else content,
            })

    async def complete(self) -> LLMReply:
        resp = await self.client.chat.completions.create(
            model=self.model, messages=self.messages, tools=self.tools, tool_choice="auto",
        )
        msg = resp.choices[0].message
        entry: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
        calls: list[ToolCall] = []
        if msg.tool_calls:
            entry["tool_calls"] = [
                {"id": c.id, "type": "function",
                 "function": {"name": c.function.name, "arguments": c.function.arguments}}
                for c in msg.tool_calls
            ]
            for c in msg.tool_calls:
                try:
                    args = json.loads(c.function.arguments or "{}")
                except ValueError:
                    args = {"_invalid_json": c.function.arguments}
                calls.append(ToolCall(c.id, c.function.name, args))
        self.messages.append(entry)
        return LLMReply(text=(msg.content or "").strip(), tool_calls=calls)


def make_llm(secrets, cfg, system: str, tools: list[dict]) -> LLM:
    if secrets.llm_provider == "anthropic":
        return AnthropicLLM(api_key=secrets.llm_api_key, model=secrets.llm_model, system=system,
                            tools=tools, timeout=cfg.llm_timeout_s, effort=cfg.llm_effort,
                            fallbacks=cfg.llm_fallbacks)
    if secrets.llm_provider == "openai":
        return OpenAICompatLLM(api_key=secrets.llm_api_key, model=secrets.llm_model, system=system,
                               tools=tools, timeout=cfg.llm_timeout_s, base_url=secrets.llm_base_url)
    raise ValueError(f"Неизвестный LLM_PROVIDER: {secrets.llm_provider}")
