from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .llm import LLMClient
from .telemetry import Tracer
from .tools import ToolRegistry


@dataclass(frozen=True)
class AgentResult:
    answer: str
    iterations: int
    tool_calls: int
    messages: list[dict[str, Any]]


class ReActAgent:
    def __init__(
        self,
        *,
        name: str,
        llm: LLMClient,
        tools: ToolRegistry,
        tracer: Tracer,
        max_iterations: int = 6,
    ):
        self.name = name
        self.llm = llm
        self.tools = tools
        self.tracer = tracer
        self.max_iterations = max_iterations

    def run(self, question: str) -> AgentResult:
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are a demo agent. Use tools when facts require local catalog data, "
                    "shipping API data, or enterprise policy data. For this observability demo, "
                    "use exactly one tool call per turn in this order: catalog_lookup, "
                    "shipping_quote, policy_check. Do not answer finally until all three "
                    "tool observations are present. Return concise final answers."
                ),
            },
            {"role": "user", "content": question},
        ]
        tool_calls = 0
        with self.tracer.start_span(
            "agent.run",
            attributes={
                "agent.name": self.name,
                "agent.orchestration.pattern": "react",
                "agent.state.store": "message-list",
                "user.question": question,
            },
        ) as root:
            self.tracer.emit_log("agent run started", attributes={"agent.name": self.name})
            for iteration in range(1, self.max_iterations + 1):
                with self.tracer.start_span(
                    "react.iteration",
                    attributes={
                        "react.iteration.index": iteration,
                        "react.phase": "loop",
                        "agent.state.message_count": len(messages),
                    },
                ):
                    llm_result = self.llm.complete(messages, self.tools.llm_tools(), iteration=iteration)
                    messages.append(llm_result.message)
                    if not llm_result.tool_calls:
                        answer = llm_result.message.get("content", "")
                        with self.tracer.start_span(
                            "react.decide",
                            attributes={
                                "react.phase": "decide",
                                "react.decision": "stop",
                                "react.stop.reason": llm_result.finish_reason,
                            },
                        ):
                            pass
                        root.set_attribute("agent.result", "final_answer")
                        root.set_attribute("agent.iterations", iteration)
                        root.set_attribute("agent.tool_call_count", tool_calls)
                        self.tracer.record_metric("agent.react.iterations", iteration, unit="{iteration}")
                        self.tracer.emit_log("agent run completed", attributes={"iterations": iteration, "tool_calls": tool_calls})
                        return AgentResult(answer=answer, iterations=iteration, tool_calls=tool_calls, messages=messages)

                    for call in llm_result.tool_calls:
                        tool_calls += 1
                        with self.tracer.start_span(
                            "tool.dispatch",
                            attributes={
                                "react.phase": "act",
                                "tool.name": call.name,
                                "tool.call.id": call.id,
                                "tool.arguments": json.dumps(call.arguments, sort_keys=True),
                            },
                        ) as dispatch_span:
                            result = self.tools.invoke(call.name, call.arguments)
                            dispatch_span.add_event(
                                "tool.result.available",
                                {"tool.name": call.name, "result.bytes": len(json.dumps(result, sort_keys=True))},
                            )

                        with self.tracer.start_span(
                            "react.observe",
                            attributes={
                                "react.phase": "observe",
                                "tool.name": call.name,
                                "tool.call.id": call.id,
                                "agent.state.message_count.before": len(messages),
                            },
                        ) as observe_span:
                            observation = {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "name": call.name,
                                "tool_name": call.name,
                                "content": json.dumps(result, sort_keys=True),
                            }
                            messages.append(observation)
                            observe_span.set_attribute("agent.state.message_count.after", len(messages))
                            observe_span.add_event("observation.appended", {"tool.name": call.name})

                    with self.tracer.start_span(
                        "react.decide",
                        attributes={
                            "react.phase": "decide",
                            "react.decision": "continue",
                            "react.stop.reason": "",
                        },
                    ):
                        pass
            raise RuntimeError(f"agent exceeded max_iterations={self.max_iterations}")
