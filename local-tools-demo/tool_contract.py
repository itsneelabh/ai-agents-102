from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


ToolArguments = dict[str, Any]
ToolResult = dict[str, Any]
ToolExecutor = Callable[[ToolArguments], ToolResult]


# PRESENTATION PAGE 2 - STEP 2: DEFINE
# ToolDefinition is the part converted to Ollama's model-facing tool format.
@dataclass(frozen=True)
class ToolDefinition:
    """The contract sent to the model."""

    name: str
    description: str
    input_schema: dict[str, Any]

    def as_ollama_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


# PRESENTATION PAGE 2 - STEP 3: BIND
# RegisteredTool joins the model-facing definition to a harness-only executor.
@dataclass(frozen=True)
class RegisteredTool:
    """A model-visible definition bound to a harness-only executor."""

    definition: ToolDefinition
    executor: ToolExecutor
    execution_kind: str
    target: str


# PRESENTATION PAGE 2 - STEP 4: REGISTER
# ToolRegistry stores each binding by name for later discovery and dispatch.
class ToolRegistry:
    """The harness lookup table for available tools."""

    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(self, tool: RegisteredTool) -> None:
        name = tool.definition.name
        if name in self._tools:
            raise ValueError(f"tool already registered: {name}")
        self._tools[name] = tool

    def definitions_for_model(self) -> list[dict[str, Any]]:
        return [tool.definition.as_ollama_tool() for tool in self._tools.values()]

    def resolve(self, name: str) -> RegisteredTool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise ValueError(f"model requested an unknown tool: {name}") from exc

    def registered_tools(self) -> tuple[RegisteredTool, ...]:
        return tuple(self._tools.values())
