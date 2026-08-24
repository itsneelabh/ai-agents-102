from __future__ import annotations

import json
import sys
import time
from typing import Any

from .telemetry import SPAN_KIND_SERVER, TelemetrySink, Tracer, env_out_dir, parse_traceparent


TOOLS = [
    {
        "name": "policy_check",
        "description": "Check enterprise shipping policy.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "sku": {"type": "string"},
                "customer_tier": {"type": "string", "enum": ["standard", "enterprise"]},
            },
            "required": ["sku", "customer_tier"],
            "additionalProperties": False,
        },
    }
]


def main() -> None:
    sink = TelemetrySink(env_out_dir())
    tracer = Tracer("policy-mcp-server", sink)
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        response = handle_request(request, tracer)
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()
        if request.get("method") == "shutdown":
            return


def handle_request(request: dict[str, Any], tracer: Tracer) -> dict[str, Any]:
    method = request.get("method")
    params = request.get("params") or {}
    request_id = request.get("id")
    parent = parse_traceparent((params.get("_meta") or {}).get("traceparent"))
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"protocolVersion": "2025-06-18", "serverInfo": {"name": "policy-mcp-server"}}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        with tracer.start_span(
            f"mcp.server tools/call {name}",
            kind=SPAN_KIND_SERVER,
            parent=parent,
            attributes={
                "rpc.system": "jsonrpc",
                "rpc.method": "tools/call",
                "mcp.transport": "stdio",
                "mcp.tool.name": name,
                "tool.type": "mcp",
            },
        ) as span:
            if name != "policy_check":
                span.set_attribute("error.type", "UnknownTool")
                return _error(request_id, -32601, f"unknown tool: {name}")
            time.sleep(0.018)
            result = policy_check(arguments)
            span.set_attribute("policy.approval_required", result["approval_required"])
            tracer.emit_log(
                "policy check completed",
                attributes={"sku": arguments.get("sku", ""), "customer_tier": arguments.get("customer_tier", "")},
            )
            tracer.record_metric("mcp.tool.calls", 1, attributes={"mcp.tool.name": name})
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "result": {
                    "content": [{"type": "text", "text": result["summary"]}],
                    "structuredContent": result,
                },
            }
    if method == "shutdown":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    return _error(request_id, -32601, f"unknown method: {method}")


def policy_check(arguments: dict[str, Any]) -> dict[str, Any]:
    tier = arguments.get("customer_tier")
    enterprise = tier == "enterprise"
    return {
        "sku": arguments.get("sku", ""),
        "customer_tier": tier,
        "approval_required": not enterprise,
        "allowed": True,
        "policy_version": "returns-shipping-2026.06",
        "summary": "Enterprise customers may ship this SKU without manual approval." if enterprise else "Standard customers require manual approval.",
    }


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


if __name__ == "__main__":
    main()

