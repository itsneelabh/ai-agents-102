from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

from .telemetry import SPAN_KIND_CLIENT, Tracer, format_traceparent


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


class LLMClient(Protocol):
    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, iteration: int) -> LLMResult:
        ...


class MockLLMClient:
    def __init__(self, base_url: str, tracer: Tracer):
        self.base_url = base_url.rstrip("/")
        self.tracer = tracer

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, iteration: int) -> LLMResult:
        payload = {
            "model": "mock-react-llm",
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "metadata": {"react.iteration": iteration},
        }
        data = json.dumps(payload).encode("utf-8")
        with self.tracer.start_span(
            "llm.reason",
            kind=SPAN_KIND_CLIENT,
            attributes={
                "react.phase": "reason",
                "react.iteration.index": iteration,
                "gen_ai.system": "demo-mock-provider",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": "mock-react-llm",
                "gen_ai.request.tool_count": len(tools),
                "server.address": self.base_url,
            },
        ) as span:
            request = urllib.request.Request(
                f"{self.base_url}/v1/chat/completions",
                data=data,
                headers={
                    "content-type": "application/json",
                    "traceparent": format_traceparent(span.context),
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                raw = response.read().decode("utf-8")
                status = response.status
            body = json.loads(raw)
            choice = body["choices"][0]
            message = choice["message"]
            tool_calls = [_parse_tool_call(call) for call in message.get("tool_calls", [])]
            span.set_attribute("http.response.status_code", status)
            span.set_attribute("gen_ai.response.finish_reasons", choice["finish_reason"])
            span.set_attribute("gen_ai.usage.input_tokens", body["usage"]["prompt_tokens"])
            span.set_attribute("gen_ai.usage.output_tokens", body["usage"]["completion_tokens"])
            if tool_calls:
                span.add_event(
                    "react.action.proposed",
                    {
                        "tool.name": tool_calls[0].name,
                        "tool.arguments": json.dumps(tool_calls[0].arguments, sort_keys=True),
                    },
                )
            return LLMResult(
                message=message,
                tool_calls=tool_calls,
                finish_reason=choice["finish_reason"],
                usage=body["usage"],
            )


def _parse_tool_call(call: dict[str, Any]) -> ToolCall:
    return ToolCall(
        id=call["id"],
        name=call["function"]["name"],
        arguments=json.loads(call["function"]["arguments"]),
    )


class OllamaLLMClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        tracer: Tracer,
        *,
        timeout_seconds: float = 120,
        options: dict[str, Any] | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.tracer = tracer
        self.timeout_seconds = timeout_seconds
        self.options = options or {"temperature": 0, "seed": 7}

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], *, iteration: int) -> LLMResult:
        payload = {
            "model": self.model,
            "messages": normalize_ollama_messages(messages),
            "tools": tools,
            "stream": False,
            "options": self.options,
            "metadata": {"react.iteration": iteration},
        }
        data = json.dumps(payload).encode("utf-8")
        with self.tracer.start_span(
            "llm.reason",
            kind=SPAN_KIND_CLIENT,
            attributes={
                "react.phase": "reason",
                "react.iteration.index": iteration,
                "gen_ai.system": "ollama",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": self.model,
                "gen_ai.request.tool_count": len(tools),
                "server.address": self.base_url,
                "url.path": "/api/chat",
            },
        ) as span:
            request = urllib.request.Request(
                f"{self.base_url}/api/chat",
                data=data,
                headers={
                    "content-type": "application/json",
                    "traceparent": format_traceparent(span.context),
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read().decode("utf-8")
                status = response.status
            body = json.loads(raw)
            result = parse_ollama_response(body, iteration=iteration)
            span.set_attribute("http.response.status_code", status)
            span.set_attribute("gen_ai.response.model", body.get("model", self.model))
            span.set_attribute("gen_ai.response.finish_reasons", result.finish_reason)
            span.set_attribute("gen_ai.usage.input_tokens", result.usage.get("prompt_tokens", 0))
            span.set_attribute("gen_ai.usage.output_tokens", result.usage.get("completion_tokens", 0))
            span.set_attribute("ollama.total_duration.ns", body.get("total_duration", 0))
            span.set_attribute("ollama.load_duration.ns", body.get("load_duration", 0))
            if result.tool_calls:
                span.add_event(
                    "react.action.proposed",
                    {
                        "tool.name": result.tool_calls[0].name,
                        "tool.arguments": json.dumps(result.tool_calls[0].arguments, sort_keys=True),
                    },
                )
            return result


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
    name = function.get("name", "")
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
    return {
        "function": {
            "name": function.get("name", ""),
            "arguments": arguments,
        }
    }
