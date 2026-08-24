from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .telemetry import SPAN_KIND_CLIENT, TelemetrySink, Tracer, format_traceparent


ToolHandler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler

    def as_llm_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class ToolRegistry:
    def __init__(self, tools: list[ToolSpec]):
        self._tools = {tool.name: tool for tool in tools}

    def llm_tools(self) -> list[dict[str, Any]]:
        return [tool.as_llm_tool() for tool in self._tools.values()]

    def invoke(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name not in self._tools:
            raise KeyError(f"unknown tool: {name}")
        return self._tools[name].handler(arguments)


def catalog_lookup_tool(tracer: Tracer) -> ToolSpec:
    def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        with tracer.start_span(
            "tool.internal catalog_lookup",
            attributes={
                "tool.name": "catalog_lookup",
                "tool.type": "internal",
                "tool.boundary": "in-process",
                "db.system": "in-memory",
                "product.sku": arguments["sku"],
            },
        ) as span:
            time.sleep(0.01)
            result = {
                "sku": arguments["sku"],
                "name": "Demo Laptop 13",
                "available_units": 42,
                "weight_lb": 2.8,
                "hazmat": False,
            }
            span.add_event("catalog.record.loaded", {"available_units": result["available_units"]})
            tracer.emit_log("catalog lookup completed", attributes={"sku": arguments["sku"]})
            tracer.record_metric("agent.tool.calls", 1, attributes={"tool.name": "catalog_lookup", "tool.type": "internal"})
            return result

    return ToolSpec(
        name="catalog_lookup",
        description="Look up product catalog facts from local in-process code.",
        parameters={
            "type": "object",
            "properties": {"sku": {"type": "string"}},
            "required": ["sku"],
            "additionalProperties": False,
        },
        handler=handler,
    )


def shipping_quote_tool(base_url: str, tracer: Tracer) -> ToolSpec:
    def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        with tracer.start_span(
            "tool.api shipping_quote",
            attributes={
                "tool.name": "shipping_quote",
                "tool.type": "api",
                "tool.boundary": "http",
                "api.name": "shipping",
            },
        ):
            payload = {"sku": arguments["sku"], "destination": arguments["destination"]}
            return _post_json(
                tracer,
                f"{base_url.rstrip('/')}/v1/shipping/quote",
                payload,
                span_name="HTTP POST /v1/shipping/quote",
                attributes={
                    "api.operation": "quote",
                    "tool.name": "shipping_quote",
                    "tool.type": "api",
                    "shipping.destination": arguments["destination"],
                },
            )

    return ToolSpec(
        name="shipping_quote",
        description="Get a shipping quote and ETA from an HTTP API.",
        parameters={
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
                "destination": {"type": "string"},
            },
            "required": ["sku", "destination"],
            "additionalProperties": False,
        },
        handler=handler,
    )


def mcp_policy_tool(client: "MCPClient", tracer: Tracer) -> ToolSpec:
    def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        with tracer.start_span(
            "tool.mcp policy_check",
            attributes={
                "tool.name": "policy_check",
                "tool.type": "mcp",
                "tool.boundary": "json-rpc/stdio",
                "mcp.transport": "stdio",
            },
        ):
            result = client.call_tool("policy_check", arguments)
            tracer.record_metric("agent.tool.calls", 1, attributes={"tool.name": "policy_check", "tool.type": "mcp"})
            return result

    return ToolSpec(
        name="policy_check",
        description="Check enterprise shipping policy through an MCP JSON-RPC tool server.",
        parameters={
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
                "customer_tier": {"type": "string", "enum": ["standard", "enterprise"]},
            },
            "required": ["sku", "customer_tier"],
            "additionalProperties": False,
        },
        handler=handler,
    )


class MCPClient:
    def __init__(self, sink: TelemetrySink, tracer: Tracer):
        self.sink = sink
        self.tracer = tracer
        self._next_id = 1
        root = Path(__file__).resolve().parents[2]
        env = dict(os.environ)
        env["TOOL_DEMO_TELEMETRY_OUT"] = str(sink.out_dir)
        pythonpath = str(root / "src")
        env["PYTHONPATH"] = pythonpath if not env.get("PYTHONPATH") else f"{pythonpath}:{env['PYTHONPATH']}"
        self.process = subprocess.Popen(
            [sys.executable, "-m", "tool_calling_demo.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.request("initialize", {"clientInfo": {"name": "react-agent", "version": "0.1.0"}})
        self.request("tools/list", {})

    def close(self) -> None:
        if self.process.poll() is None:
            try:
                self.request("shutdown", {})
            except Exception:
                pass
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None and not stream.closed:
                stream.close()

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        with self.tracer.start_span(
            f"mcp.client tools/call {name}",
            kind=SPAN_KIND_CLIENT,
            attributes={
                "rpc.system": "jsonrpc",
                "rpc.method": "tools/call",
                "server.address": "policy-mcp-server",
                "mcp.transport": "stdio",
                "mcp.tool.name": name,
                "tool.type": "mcp",
            },
        ) as span:
            response = self.request(
                "tools/call",
                {
                    "name": name,
                    "arguments": arguments,
                    "_meta": {"traceparent": format_traceparent(span.context)},
                },
            )
            span.add_event("mcp.response.received", {"mcp.tool.name": name})
            return response["result"]["structuredContent"]

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.process.stdin is None or self.process.stdout is None:
            raise RuntimeError("MCP process streams are unavailable")
        request_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        self.process.stdin.write(json.dumps(payload) + "\n")
        self.process.stdin.flush()
        line = self.process.stdout.readline()
        if not line:
            stderr = self.process.stderr.read() if self.process.stderr else ""
            raise RuntimeError(f"MCP server exited before response: {stderr}")
        response = json.loads(line)
        if "error" in response:
            raise RuntimeError(response["error"])
        return response


def _post_json(
    tracer: Tracer,
    url: str,
    payload: dict[str, Any],
    *,
    span_name: str,
    attributes: dict[str, Any],
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    with tracer.start_span(
        span_name,
        kind=SPAN_KIND_CLIENT,
        attributes={
            "http.request.method": "POST",
            "url.full": url,
            "network.protocol.name": "http",
            **attributes,
        },
    ) as span:
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "content-type": "application/json",
                "traceparent": format_traceparent(span.context),
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            raw = response.read().decode("utf-8")
            span.set_attribute("http.response.status_code", response.status)
        result = json.loads(raw)
        span.add_event("http.response.body.received", {"response.bytes": len(raw)})
        tracer.record_metric("agent.tool.calls", 1, attributes={"tool.name": "shipping_quote", "tool.type": "api"})
        return result
