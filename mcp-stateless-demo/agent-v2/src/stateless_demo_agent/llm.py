from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class LLMResult:
    message: dict[str, Any]
    tool_calls: list[ToolCall]
    finish_reason: str
    usage: dict[str, int]


def parse_ollama_response(body: dict[str, Any], *, iteration: int) -> LLMResult:
    message = body.get("message") or {"role": "assistant", "content": ""}
    tool_calls = [
        _parse_ollama_tool_call(call, iteration=iteration, index=index)
        for index, call in enumerate(message.get("tool_calls") or [], start=1)
    ]
    finish_reason = "tool_calls" if tool_calls else body.get("done_reason", "stop")
    usage = {
        "prompt_tokens": int(body.get("prompt_eval_count") or 0),
        "completion_tokens": int(body.get("eval_count") or 0),
        "total_tokens": int(body.get("prompt_eval_count") or 0) + int(body.get("eval_count") or 0),
    }
    return LLMResult(message=message, tool_calls=tool_calls, finish_reason=finish_reason, usage=usage)


def normalize_ollama_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role", "user")
        if role == "tool":
            normalized.append(
                {
                    "role": "tool",
                    "content": message.get("content", ""),
                    "tool_name": message.get("tool_name") or message.get("name", ""),
                }
            )
            continue
        entry: dict[str, Any] = {"role": role, "content": message.get("content", "")}
        if role == "assistant" and message.get("tool_calls"):
            entry["tool_calls"] = [_ollama_tool_call_for_history(call) for call in message["tool_calls"]]
        normalized.append(entry)
    return normalized


def _parse_ollama_tool_call(call: dict[str, Any], *, iteration: int, index: int) -> ToolCall:
    function = call.get("function") or {}
    name = str(function.get("name") or "")
    arguments = function.get("arguments") or {}
    if isinstance(arguments, str):
        arguments = json.loads(arguments)
    return ToolCall(
        id=call.get("id") or f"ollama_call_{iteration}_{index}_{name}",
        name=name,
        arguments=arguments,
    )


def _ollama_tool_call_for_history(call: dict[str, Any]) -> dict[str, Any]:
    function = call.get("function") or {}
    arguments = function.get("arguments") or {}
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            arguments = {}
    return {"function": {"name": function.get("name", ""), "arguments": arguments}}
