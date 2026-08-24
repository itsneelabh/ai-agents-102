from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from typing import Any

import httpx
from jsonschema import ValidationError, validate

from tool_contract import ToolRegistry


HARNESS_OUTPUT = "HARNESS"
MODEL_OUTPUT = "MODEL"
TOOL_OUTPUT = "TOOL"

_OUTPUT_COLORS = {
    HARNESS_OUTPUT: "\033[96m",  # bright cyan
    MODEL_OUTPUT: "\033[95m",  # bright magenta
    TOOL_OUTPUT: "\033[93m",  # bright yellow
}
_RESET_COLOR = "\033[0m"


@dataclass(frozen=True)
class ToolRequest:
    name: str
    arguments: dict[str, Any]


class OllamaClient:
    """The small provider client used by this teaching harness."""

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float = 180,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds

    def verify_model(self) -> None:
        response = httpx.get(f"{self.base_url}/api/tags", timeout=5)
        response.raise_for_status()
        installed = {
            item.get("name")
            for item in response.json().get("models", [])
            if isinstance(item, dict)
        }
        if self.model not in installed:
            available = ", ".join(sorted(name for name in installed if name)) or "none"
            raise RuntimeError(
                f"Ollama model {self.model!r} is not installed; available models: {available}"
            )

    def build_request(
        self,
        *,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return {
            "model": self.model,
            "messages": messages,
            "tools": tools,
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "seed": 7},
        }

    def send(self, request: dict[str, Any]) -> dict[str, Any]:
        response = httpx.post(
            f"{self.base_url}/api/chat",
            json=request,
            timeout=self.timeout_seconds,
        )
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict):
            raise RuntimeError("Ollama returned a non-object response")
        return body


class AgentHarness:
    """A deliberately small tool-calling loop with every harness step visible."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        ollama: OllamaClient,
        max_iterations: int = 6,
    ) -> None:
        self.registry = registry
        self.ollama = ollama
        self.max_iterations = max_iterations

    def run(self, question: str) -> str:
        # PRESENTATION PAGE 3 - STEP 5: DISCOVER / FILTER
        # Read the registered definitions available for this model request.
        # This small demo allows all registered tools; a larger harness would
        # filter this list by agent, user, task, tenant, and policy.
        tools_for_model = self.registry.definitions_for_model()
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are demonstrating AI tool calling. The harness executes tools for you. "
                    "For the user's request, call get_current_time and get_service_details before "
                    "answering. Use the tool results as facts and do not invent missing details."
                ),
            },
            {"role": "user", "content": question},
        ]

        for iteration in range(1, self.max_iterations + 1):
            # PRESENTATION PAGE 3 - STEP 6: ADVERTISE
            # Send only tool definitions to Ollama, not Python executors.
            request = self.ollama.build_request(
                messages=messages,
                tools=tools_for_model,
            )
            _show(
                f"MODEL REQUEST - ITERATION {iteration}",
                {
                    "model": request["model"],
                    "messages": request["messages"],
                    "tools": request["tools"],
                },
                source=MODEL_OUTPUT,
            )
            response = self.ollama.send(request)

            message = response.get("message") or {"role": "assistant", "content": ""}
            _show(
                f"MODEL RESPONSE - ITERATION {iteration}",
                {
                    "message": message,
                    "done_reason": response.get("done_reason"),
                },
                source=MODEL_OUTPUT,
            )
            messages.append(_assistant_message_for_history(message))

            # PRESENTATION PAGE 3 - STEP 7: MODEL SELECTS
            # Parse the tool name and structured arguments proposed by Ollama.
            tool_requests = _parse_tool_requests(message)
            if not tool_requests:
                answer = str(message.get("content") or "").strip()
                _show("FINAL ANSWER", answer, source=MODEL_OUTPUT)
                return answer

            for request_from_model in tool_requests:
                # PRESENTATION PAGE 3 - STEPS 8 AND 9 continue in _invoke().
                result = self._invoke(request_from_model)

                # PRESENTATION PAGE 3 - STEP 10: OBSERVE
                # Add the tool result to the conversation for the next turn.
                observation = {
                    "role": "tool",
                    "tool_name": request_from_model.name,
                    "content": json.dumps(result, sort_keys=True),
                }
                messages.append(observation)
                _show("TOOL OBSERVATION ADDED TO MESSAGE HISTORY", observation)

        raise RuntimeError(
            f"model did not return a final answer after {self.max_iterations} iterations"
        )

    def _invoke(self, request: ToolRequest) -> dict[str, Any]:
        # PRESENTATION PAGE 3 - STEP 8: RESOLVE / DISPATCH
        # Turn the model-selected name back into the trusted registered tool.
        _show(
            "REGISTRY LOOKUP",
            {"requested_tool": request.name, "arguments": request.arguments},
        )
        tool = self.registry.resolve(request.name)
        _show(
            "EXECUTOR RESOLVED",
            {
                "tool": tool.definition.name,
                "execution_kind": tool.execution_kind,
                "target": tool.target,
            },
        )

        try:
            validate(
                instance=request.arguments,
                schema=tool.definition.input_schema,
            )
        except ValidationError as exc:
            raise ValueError(
                f"arguments for {request.name!r} failed JSON Schema validation: {exc.message}"
            ) from exc

        _show(
            "ARGUMENT VALIDATION",
            {
                "tool": request.name,
                "status": "passed",
                "schema": tool.definition.input_schema,
            },
        )
        _show(
            "EXECUTOR INVOCATION",
            {
                "execution_kind": tool.execution_kind,
                "target": tool.target,
                "arguments": request.arguments,
            },
            source=TOOL_OUTPUT,
        )

        # PRESENTATION PAGE 3 - STEP 9: EXECUTE
        # The harness invokes the trusted executor; the model never does this.
        result = tool.executor(request.arguments)
        _show("TOOL RESULT", result, source=TOOL_OUTPUT)
        return result


def _parse_tool_requests(message: dict[str, Any]) -> list[ToolRequest]:
    requests: list[ToolRequest] = []
    for item in message.get("tool_calls") or []:
        function = item.get("function") or {}
        arguments = function.get("arguments") or {}
        if isinstance(arguments, str):
            arguments = json.loads(arguments)
        if not isinstance(arguments, dict):
            raise ValueError("model returned non-object tool arguments")
        requests.append(
            ToolRequest(
                name=str(function.get("name") or ""),
                arguments=arguments,
            )
        )
    return requests


def _assistant_message_for_history(message: dict[str, Any]) -> dict[str, Any]:
    history_message: dict[str, Any] = {
        "role": "assistant",
        "content": message.get("content") or "",
    }
    if message.get("tool_calls"):
        history_message["tool_calls"] = message["tool_calls"]
    return history_message


def print_section_header(title: str, *, source: str = HARNESS_OUTPUT) -> None:
    label = f"[{source}] {title}"
    header = f"\n{'=' * 88}\n{label}\n{'=' * 88}"
    if sys.stdout.isatty() and "NO_COLOR" not in os.environ:
        header = f"{_OUTPUT_COLORS[source]}{header}{_RESET_COLOR}"
    print(header)


def _show(title: str, payload: Any, *, source: str = HARNESS_OUTPUT) -> None:
    print_section_header(title, source=source)
    if isinstance(payload, str):
        print(payload)
    else:
        print(json.dumps(payload, indent=2, sort_keys=False))
