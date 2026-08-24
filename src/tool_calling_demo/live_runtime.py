from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Awaitable, Callable

import httpx
from opentelemetry import propagate, trace
from opentelemetry.trace import SpanKind, Status, StatusCode

from .llm import LLMResult, ToolCall, normalize_ollama_messages, parse_ollama_response
from .live_telemetry import LiveTelemetry, requested_trace_id


DEFAULT_QUESTION = "Can we ship demo-laptop-13 to Austin, TX?"
TERMINAL_STATES = {"completed", "failed", "cancelled"}


@dataclass(frozen=True)
class RunEvent:
    id: int
    type: str
    phase: str
    title: str
    timestamp: float
    details: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "phase": self.phase,
            "title": self.title,
            "timestamp": self.timestamp,
            "details": self.details,
        }


@dataclass
class RunRecord:
    run_id: str
    trace_id: str
    question: str
    mode: str
    status: str = "queued"
    answer: str | None = None
    error: str | None = None
    iterations: int = 0
    tool_calls: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    events: list[RunEvent] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)

    def as_dict(self, jaeger_base_url: str) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "trace_id": self.trace_id,
            "question": self.question,
            "mode": self.mode,
            "status": self.status,
            "answer": self.answer,
            "error": self.error,
            "iterations": self.iterations,
            "tool_calls": self.tool_calls,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "trace_url": f"{jaeger_base_url.rstrip('/')}/trace/{self.trace_id}",
        }


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    description: str
    boundary: str
    parameters: dict[str, Any]
    handler: Callable[
        [
            dict[str, Any],
            Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]],
        ],
        Awaitable[dict[str, Any]],
    ]

    def llm_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def public_schema(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "boundary": self.boundary,
            "parameters": self.parameters,
        }


class ToolCallingHarness:
    def __init__(self, telemetry: LiveTelemetry):
        self.telemetry = telemetry
        self.ollama_url = os.environ.get("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
        self.ollama_model = os.environ.get("OLLAMA_MODEL", "gemma4:12b")
        self.shipping_url = os.environ.get("SHIPPING_API_URL", "http://127.0.0.1:8081").rstrip("/")
        self.ollama_timeout = float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "240"))
        self.demo_delay = float(os.environ.get("DEMO_EVENT_DELAY_SECONDS", "0.35"))
        self.run_counter = telemetry.meter.create_counter("agent.runs")
        self.tool_counter = telemetry.meter.create_counter("agent.tool.calls")
        self.llm_duration = telemetry.meter.create_histogram("agent.llm.duration", unit="s")
        self.tools = self._build_tools()

    def tool_schemas(self) -> list[dict[str, Any]]:
        return [tool.public_schema() for tool in self.tools.values()]

    async def execute(
        self,
        record: RunRecord,
        emit: Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]],
    ) -> tuple[str, int, int]:
        system_prompt = (
            "You are the guided agent in a tool-calling demonstration. The harness, not you, executes tools. "
            "Use one tool per turn. First call catalog_lookup for product facts, then call shipping_quote for "
            "the destination. Answer only after both observations are available."
        )
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": record.question},
        ]
        tool_calls = 0
        self.run_counter.add(1, {"mode": record.mode})

        with requested_trace_id(record.trace_id):
            with self.telemetry.tracer.start_as_current_span(
                "agent.run",
                attributes={
                    "agent.name": "tool-calling-basics-agent",
                    "agent.orchestration.pattern": "react",
                    "agent.run.id": record.run_id,
                    "agent.mode": record.mode,
                    "user.question": record.question,
                },
            ) as root:
                await emit("run.started", "run", "Harness accepted the run", {"mode": record.mode})
                self.telemetry.logger.info(
                    "agent run started", extra={"run_id": record.run_id, "mode": record.mode}
                )
                try:
                    for iteration in range(1, 6):
                        record.iterations = iteration
                        with self.telemetry.tracer.start_as_current_span(
                            "react.iteration",
                            attributes={
                                "react.iteration.index": iteration,
                                "react.phase": "loop",
                                "agent.state.message_count": len(messages),
                            },
                        ):
                            await emit(
                                "react.iteration.started",
                                "reason",
                                f"ReAct iteration {iteration}",
                                {"message_count": len(messages)},
                            )
                            llm_result = await self._reason(messages, iteration, record.mode, emit)
                            messages.append(llm_result.message)

                            if not llm_result.tool_calls:
                                answer = llm_result.message.get("content", "") or "The model returned no final answer."
                                with self.telemetry.tracer.start_as_current_span(
                                    "react.decide",
                                    attributes={
                                        "react.phase": "decide",
                                        "react.decision": "stop",
                                        "react.stop.reason": llm_result.finish_reason,
                                    },
                                ):
                                    await emit(
                                        "react.decision",
                                        "decide",
                                        "Harness stopped the loop",
                                        {"decision": "stop", "reason": llm_result.finish_reason},
                                    )
                                root.set_attribute("agent.iterations", iteration)
                                root.set_attribute("agent.tool_call_count", tool_calls)
                                root.set_attribute("agent.result", "final_answer")
                                self.telemetry.logger.info(
                                    "agent run completed",
                                    extra={"run_id": record.run_id, "iterations": iteration, "tool_calls": tool_calls},
                                )
                                return answer, iteration, tool_calls

                            for call in llm_result.tool_calls[:1]:
                                tool_calls += 1
                                result = await self._dispatch(call, emit)
                                messages.append(
                                    {
                                        "role": "tool",
                                        "tool_call_id": call.id,
                                        "name": call.name,
                                        "tool_name": call.name,
                                        "content": json.dumps(result, sort_keys=True),
                                    }
                                )
                                with self.telemetry.tracer.start_as_current_span(
                                    "react.observe",
                                    attributes={
                                        "react.phase": "observe",
                                        "tool.name": call.name,
                                        "tool.call.id": call.id,
                                        "agent.state.message_count": len(messages),
                                    },
                                ) as observe_span:
                                    observe_span.add_event("observation.appended")
                                    await emit(
                                        "react.observation",
                                        "observe",
                                        f"Observation appended from {call.name}",
                                        {"tool": call.name, "result": result, "message_count": len(messages)},
                                    )
                                with self.telemetry.tracer.start_as_current_span(
                                    "react.decide",
                                    attributes={"react.phase": "decide", "react.decision": "continue"},
                                ):
                                    await emit(
                                        "react.decision",
                                        "decide",
                                        "Harness continued the loop",
                                        {"decision": "continue"},
                                    )
                    raise RuntimeError("agent exceeded max_iterations=5")
                except Exception as exc:
                    root.record_exception(exc)
                    root.set_status(Status(StatusCode.ERROR, str(exc)))
                    self.telemetry.logger.exception("agent run failed", extra={"run_id": record.run_id})
                    raise

    async def _reason(
        self,
        messages: list[dict[str, Any]],
        iteration: int,
        mode: str,
        emit: Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]],
    ) -> LLMResult:
        started = time.perf_counter()
        request_payload = self._llm_request_payload(messages, mode)
        provider = "ollama" if mode == "ollama" else "demo-mock-provider"
        endpoint = f"{self.ollama_url}/api/chat" if mode == "ollama" else "in-process://mock-react-llm/chat"
        with self.telemetry.tracer.start_as_current_span(
            "llm.reason",
            kind=SpanKind.CLIENT,
            attributes={
                "react.phase": "reason",
                "react.iteration.index": iteration,
                "gen_ai.system": provider,
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": self.ollama_model if mode == "ollama" else "mock-react-llm",
                "gen_ai.request.tool_count": len(self.tools),
            },
        ) as span:
            await emit(
                "llm.request",
                "reason",
                "Harness sent messages and tool schemas to the model",
                {
                    "provider": provider,
                    "endpoint": endpoint,
                    "model": request_payload["model"],
                    "tool_count": len(self.tools),
                    "request": request_payload,
                },
            )
            if mode == "ollama":
                result, provider_response = await self._ollama_complete(request_payload, iteration)
            else:
                await asyncio.sleep(max(self.demo_delay, 0.15))
                result = self._mock_complete(messages, iteration)
                provider_response = {
                    "provider": "demo-mock-provider",
                    "message": result.message,
                    "finish_reason": result.finish_reason,
                    "usage": result.usage,
                }
            duration = time.perf_counter() - started
            self.llm_duration.record(duration, {"mode": mode})
            span.set_attribute("gen_ai.response.finish_reasons", result.finish_reason)
            span.set_attribute("gen_ai.usage.input_tokens", result.usage.get("prompt_tokens", 0))
            span.set_attribute("gen_ai.usage.output_tokens", result.usage.get("completion_tokens", 0))
            span.set_attribute("llm.duration.ms", round(duration * 1000, 2))
            details: dict[str, Any] = {
                "finish_reason": result.finish_reason,
                "duration_ms": round(duration * 1000, 1),
                "usage": result.usage,
                "response": provider_response,
            }
            if result.tool_calls:
                call = result.tool_calls[0]
                details.update({"tool": call.name, "arguments": call.arguments})
                span.add_event(
                    "llm.tool_call.proposed",
                    {"tool.name": call.name, "tool.arguments": json.dumps(call.arguments, sort_keys=True)},
                )
                title = f"Model proposed {call.name}"
            else:
                details["answer"] = result.message.get("content", "")
                title = "Model returned a final answer"
            await emit("llm.response", "reason", title, details)
            return result

    async def _dispatch(
        self,
        call: ToolCall,
        emit: Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]],
    ) -> dict[str, Any]:
        with self.telemetry.tracer.start_as_current_span(
            "tool.dispatch",
            attributes={
                "react.phase": "act",
                "tool.name": call.name,
                "tool.call.id": call.id,
                "tool.arguments": json.dumps(call.arguments, sort_keys=True),
            },
        ) as dispatch:
            await emit(
                "tool.proposed",
                "act",
                f"Harness received proposal for {call.name}",
                {"tool": call.name, "arguments": call.arguments},
            )
            tool = self.tools.get(call.name)
            if tool is None:
                raise ValueError(f"unknown tool: {call.name}")
            self._validate(tool, call.arguments)
            dispatch.add_event("tool.arguments.validated")
            await emit(
                "tool.validated",
                "act",
                "Arguments passed schema validation",
                {"tool": call.name, "boundary": tool.boundary},
            )
            await emit(
                "tool.execution.started",
                "act",
                f"Harness invoked {tool.boundary} executor",
                {
                    "tool": call.name,
                    "boundary": tool.boundary,
                    "request": {"arguments": call.arguments},
                },
            )
            result = await tool.handler(call.arguments, emit)
            dispatch.add_event("tool.result.available", {"result.bytes": len(json.dumps(result))})
            self.tool_counter.add(1, {"tool.name": call.name, "tool.boundary": tool.boundary})
            await emit(
                "tool.execution.completed",
                "act",
                f"{call.name} returned to the harness",
                {
                    "tool": call.name,
                    "boundary": tool.boundary,
                    "response": {"result": result},
                    "result": result,
                },
            )
            return result

    async def _ollama_complete(
        self,
        payload: dict[str, Any],
        iteration: int,
    ) -> tuple[LLMResult, dict[str, Any]]:
        async with httpx.AsyncClient(timeout=self.ollama_timeout) as client:
            response = await client.post(f"{self.ollama_url}/api/chat", json=payload)
            response.raise_for_status()
        body = response.json()
        return parse_ollama_response(body, iteration=iteration), body

    def _llm_request_payload(
        self,
        messages: list[dict[str, Any]],
        mode: str,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.ollama_model if mode == "ollama" else "mock-react-llm",
            "messages": (
                normalize_ollama_messages(messages)
                if mode == "ollama"
                else json.loads(json.dumps(messages))
            ),
            "tools": [tool.llm_schema() for tool in self.tools.values()],
            "stream": False,
            "options": {"temperature": 0, "seed": 7},
        }
        if mode == "ollama":
            payload["think"] = False
        return payload

    def _mock_complete(self, messages: list[dict[str, Any]], iteration: int) -> LLMResult:
        observed = {
            message.get("name") or message.get("tool_name")
            for message in messages
            if message.get("role") == "tool"
        }
        if "catalog_lookup" not in observed:
            return self._mock_tool_result(iteration, "catalog_lookup", {"sku": "demo-laptop-13"})
        if "shipping_quote" not in observed:
            return self._mock_tool_result(
                iteration,
                "shipping_quote",
                {"sku": "demo-laptop-13", "destination": "Austin, TX"},
            )
        content = (
            "Demo Laptop 13 is in stock and can ship to Austin, TX by BlueLine Ground in 3 days "
            "for $18.75."
        )
        return LLMResult(
            message={"role": "assistant", "content": content},
            tool_calls=[],
            finish_reason="stop",
            usage={"prompt_tokens": 286, "completion_tokens": 28, "total_tokens": 314},
        )

    @staticmethod
    def _mock_tool_result(iteration: int, name: str, arguments: dict[str, Any]) -> LLMResult:
        call = ToolCall(id=f"mock_{iteration}_{name}", name=name, arguments=arguments)
        return LLMResult(
            message={
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": call.id, "type": "function", "function": {"name": name, "arguments": arguments}}
                ],
            },
            tool_calls=[call],
            finish_reason="tool_calls",
            usage={"prompt_tokens": 96 + iteration * 38, "completion_tokens": 18, "total_tokens": 114 + iteration * 38},
        )

    @staticmethod
    def _validate(tool: ToolDefinition, arguments: dict[str, Any]) -> None:
        schema = tool.parameters
        required = set(schema.get("required", []))
        missing = sorted(required - set(arguments))
        if missing:
            raise ValueError(f"missing required arguments for {tool.name}: {missing}")
        allowed = set(schema.get("properties", {}))
        unexpected = sorted(set(arguments) - allowed)
        if unexpected:
            raise ValueError(f"unexpected arguments for {tool.name}: {unexpected}")
        for name, value in arguments.items():
            if schema["properties"][name].get("type") == "string" and not isinstance(value, str):
                raise ValueError(f"argument {name!r} for {tool.name} must be a string")

    def _build_tools(self) -> dict[str, ToolDefinition]:
        return {
            "catalog_lookup": ToolDefinition(
                name="catalog_lookup",
                description="Look up product catalog facts in local application code.",
                boundary="internal function",
                parameters={
                    "type": "object",
                    "properties": {"sku": {"type": "string"}},
                    "required": ["sku"],
                    "additionalProperties": False,
                },
                handler=self._catalog_lookup,
            ),
            "shipping_quote": ToolDefinition(
                name="shipping_quote",
                description="Get a shipping quote and ETA from the shipping REST API.",
                boundary="REST API",
                parameters={
                    "type": "object",
                    "properties": {
                        "sku": {"type": "string"},
                        "destination": {"type": "string"},
                    },
                    "required": ["sku", "destination"],
                    "additionalProperties": False,
                },
                handler=self._shipping_quote,
            ),
        }

    async def _catalog_lookup(
        self,
        arguments: dict[str, Any],
        _: Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]],
    ) -> dict[str, Any]:
        with self.telemetry.tracer.start_as_current_span(
            "tool.internal catalog_lookup",
            attributes={
                "tool.name": "catalog_lookup",
                "tool.type": "internal",
                "tool.boundary": "in-process",
                "product.sku": arguments["sku"],
            },
        ) as span:
            await asyncio.sleep(self.demo_delay)
            result = {
                "sku": arguments["sku"],
                "name": "Demo Laptop 13",
                "available_units": 42,
                "weight_lb": 2.8,
                "hazmat": False,
            }
            span.add_event("catalog.record.loaded", {"available_units": result["available_units"]})
            self.telemetry.logger.info("catalog lookup completed", extra={"sku": arguments["sku"]})
            return result

    async def _shipping_quote(
        self,
        arguments: dict[str, Any],
        emit: Callable[[str, str, str, dict[str, Any] | None], Awaitable[None]],
    ) -> dict[str, Any]:
        with self.telemetry.tracer.start_as_current_span(
            "tool.api shipping_quote",
            attributes={
                "tool.name": "shipping_quote",
                "tool.type": "api",
                "tool.boundary": "http",
            },
        ):
            headers: dict[str, str] = {}
            propagate.inject(headers)
            with self.telemetry.tracer.start_as_current_span(
                "HTTP POST /v1/shipping/quote",
                kind=SpanKind.CLIENT,
                attributes={
                    "http.request.method": "POST",
                    "url.full": f"{self.shipping_url}/v1/shipping/quote",
                    "server.address": self.shipping_url,
                    "tool.name": "shipping_quote",
                },
            ) as span:
                # Inject after the client span starts so the server becomes its child.
                headers.clear()
                propagate.inject(headers)
                request_body = {
                    "sku": arguments["sku"],
                    "destination": arguments["destination"],
                }
                await emit(
                    "api.request",
                    "act",
                    "HTTP request sent to shipping-api",
                    {
                        "tool": "shipping_quote",
                        "boundary": "REST API",
                        "request": {
                            "method": "POST",
                            "url": f"{self.shipping_url}/v1/shipping/quote",
                            "headers": {
                                "content-type": "application/json",
                                "traceparent": headers.get("traceparent", ""),
                            },
                            "body": request_body,
                        },
                    },
                )
                async with httpx.AsyncClient(timeout=10) as client:
                    response = await client.post(
                        f"{self.shipping_url}/v1/shipping/quote",
                        json=request_body,
                        headers=headers,
                    )
                    span.set_attribute("http.response.status_code", response.status_code)
                    response_body = response.json()
                    await emit(
                        "api.response",
                        "act",
                        "HTTP response received from shipping-api",
                        {
                            "tool": "shipping_quote",
                            "boundary": "REST API",
                            "response": {
                                "status_code": response.status_code,
                                "headers": {
                                    "content-type": response.headers.get("content-type", ""),
                                },
                                "body": response_body,
                            },
                        },
                    )
                    response.raise_for_status()
                return response_body


class RunManager:
    def __init__(self, harness: ToolCallingHarness):
        self.harness = harness
        self.records: dict[str, RunRecord] = {}
        self.queue: asyncio.Queue[str] = asyncio.Queue(maxsize=20)
        self.worker_task: asyncio.Task[None] | None = None
        self.jaeger_base_url = os.environ.get("JAEGER_UI_BASE_URL", "http://jaeger.localtest.me")

    async def start(self) -> None:
        if self.worker_task is None:
            self.worker_task = asyncio.create_task(self._worker(), name="agent-run-worker")

    async def stop(self) -> None:
        if self.worker_task is not None:
            self.worker_task.cancel()
            try:
                await self.worker_task
            except asyncio.CancelledError:
                pass
            self.worker_task = None

    async def create(self, question: str, mode: str) -> RunRecord:
        run_id = secrets.token_hex(8)
        record = RunRecord(
            run_id=run_id,
            trace_id=secrets.token_hex(16),
            question=question,
            mode=mode,
        )
        self.records[run_id] = record
        await self._append(record, "run.queued", "run", "Run queued", {"queue_depth": self.queue.qsize()})
        try:
            self.queue.put_nowait(run_id)
        except asyncio.QueueFull:
            del self.records[run_id]
            raise
        return record

    def get(self, run_id: str) -> RunRecord | None:
        return self.records.get(run_id)

    async def events(self, record: RunRecord, after_id: int = 0) -> AsyncIterator[RunEvent | None]:
        cursor = after_id
        while True:
            heartbeat = False
            async with record.condition:
                available = [event for event in record.events if event.id > cursor]
                if not available and record.status in TERMINAL_STATES:
                    return
                if not available:
                    try:
                        await asyncio.wait_for(record.condition.wait(), timeout=12)
                    except TimeoutError:
                        heartbeat = True
            if heartbeat:
                yield None
                continue
            if not available:
                continue
            for event in available:
                cursor = event.id
                yield event

    async def _worker(self) -> None:
        while True:
            run_id = await self.queue.get()
            record = self.records[run_id]
            record.status = "running"
            record.updated_at = time.time()
            try:
                answer, iterations, tool_calls = await self.harness.execute(
                    record,
                    lambda event_type, phase, title, details=None: self._append(
                        record, event_type, phase, title, details
                    ),
                )
                record.answer = answer
                record.iterations = iterations
                record.tool_calls = tool_calls
                record.status = "completed"
                await self._append(
                    record,
                    "run.completed",
                    "run",
                    "Run completed",
                    {"answer": answer, "iterations": iterations, "tool_calls": tool_calls},
                )
            except Exception as exc:
                record.error = str(exc)
                record.status = "failed"
                await self._append(record, "run.failed", "run", "Run failed", {"error": str(exc)})
            finally:
                record.updated_at = time.time()
                self.queue.task_done()

    @staticmethod
    async def _append(
        record: RunRecord,
        event_type: str,
        phase: str,
        title: str,
        details: dict[str, Any] | None,
    ) -> None:
        span = trace.get_current_span()
        context = span.get_span_context()
        enriched = dict(details or {})
        enriched.setdefault("trace_id", record.trace_id)
        if context.is_valid:
            enriched["span_id"] = trace.format_span_id(context.span_id)
            span.add_event(event_type, {"demo.event.title": title})
        event = RunEvent(
            id=len(record.events) + 1,
            type=event_type,
            phase=phase,
            title=title,
            timestamp=time.time(),
            details=enriched,
        )
        async with record.condition:
            record.events.append(event)
            record.updated_at = event.timestamp
            record.condition.notify_all()
