from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .telemetry import SPAN_KIND_CLIENT, SPAN_KIND_SERVER, TelemetrySink, Tracer, format_traceparent, parse_traceparent


class JsonService:
    def __init__(self, service_name: str, handler_cls: type[BaseHTTPRequestHandler], sink: TelemetrySink):
        self.service_name = service_name
        self.tracer = Tracer(service_name, sink)
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self._server.tracer = self.tracer  # type: ignore[attr-defined]
        self._thread = threading.Thread(target=self._server.serve_forever, name=service_name, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def start(self) -> "JsonService":
        self._thread.start()
        return self

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2)


class OllamaProxyService(JsonService):
    def __init__(self, sink: TelemetrySink, upstream_base_url: str, timeout_seconds: float = 120):
        super().__init__("ollama-proxy", OllamaProxyHandler, sink)
        self._server.upstream_base_url = upstream_base_url.rstrip("/")  # type: ignore[attr-defined]
        self._server.ollama_timeout_seconds = timeout_seconds  # type: ignore[attr-defined]


class MockLLMHandler(BaseHTTPRequestHandler):
    server_version = "MockLLM/0.1"

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404)
            return
        tracer: Tracer = self.server.tracer  # type: ignore[attr-defined]
        parent = parse_traceparent(self.headers.get("traceparent"))
        body = self._read_json()
        with tracer.start_span(
            "POST /v1/chat/completions",
            kind=SPAN_KIND_SERVER,
            parent=parent,
            attributes={
                "http.request.method": "POST",
                "url.path": self.path,
                "network.protocol.name": "http",
                "server.address": "mock-llm-provider",
                "gen_ai.system": "demo-mock-provider",
                "gen_ai.operation.name": "chat",
            },
        ) as span:
            time.sleep(0.015)
            response = _next_llm_response(body)
            finish_reason = response["choices"][0]["finish_reason"]
            message = response["choices"][0]["message"]
            span.set_attribute("http.response.status_code", 200)
            span.set_attribute("gen_ai.response.finish_reasons", finish_reason)
            span.set_attribute("gen_ai.request.model", body.get("model", "mock-react-llm"))
            span.set_attribute("gen_ai.response.model", response["model"])
            span.set_attribute("gen_ai.usage.input_tokens", response["usage"]["prompt_tokens"])
            span.set_attribute("gen_ai.usage.output_tokens", response["usage"]["completion_tokens"])
            if message.get("tool_calls"):
                tool_call = message["tool_calls"][0]
                span.add_event(
                    "llm.tool_call.selected",
                    {
                        "tool.name": tool_call["function"]["name"],
                        "tool.arguments": tool_call["function"]["arguments"],
                    },
                )
            else:
                span.add_event("llm.final_answer.selected", {"content.length": len(message.get("content", ""))})
            tracer.record_metric("llm.tokens.input", response["usage"]["prompt_tokens"], unit="{token}")
            tracer.record_metric("llm.tokens.output", response["usage"]["completion_tokens"], unit="{token}")
            self._write_json(response)

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        return json.loads(raw or "{}")

    def _write_json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class ShippingAPIHandler(BaseHTTPRequestHandler):
    server_version = "ShippingAPI/0.1"

    def do_POST(self) -> None:
        if self.path != "/v1/shipping/quote":
            self.send_error(404)
            return
        tracer: Tracer = self.server.tracer  # type: ignore[attr-defined]
        parent = parse_traceparent(self.headers.get("traceparent"))
        request = self._read_json()
        with tracer.start_span(
            "POST /v1/shipping/quote",
            kind=SPAN_KIND_SERVER,
            parent=parent,
            attributes={
                "http.request.method": "POST",
                "url.path": self.path,
                "network.protocol.name": "http",
                "server.address": "shipping-api",
                "api.name": "shipping",
                "api.operation": "quote",
            },
        ) as span:
            time.sleep(0.02)
            payload = {
                "sku": request["sku"],
                "destination": request["destination"],
                "carrier": "BlueLine Ground",
                "eta_days": 3,
                "price_usd": 18.75,
                "api_correlation_id": "ship-demo-42",
            }
            span.set_attribute("http.response.status_code", 200)
            span.set_attribute("shipping.destination", request["destination"])
            span.set_attribute("shipping.carrier", payload["carrier"])
            tracer.emit_log(
                "shipping quote created",
                attributes={
                    "sku": request["sku"],
                    "destination": request["destination"],
                    "api_correlation_id": payload["api_correlation_id"],
                },
            )
            tracer.record_metric("api.shipping.quote.count", 1, attributes={"destination": request["destination"]})
            self._write_json(payload)

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("content-length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        return json.loads(raw or "{}")

    def _write_json(self, payload: dict[str, Any]) -> None:
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def _next_llm_response(request: dict[str, Any]) -> dict[str, Any]:
    messages = request.get("messages", [])
    observed = {
        message.get("name") or message.get("tool_name")
        for message in messages
        if message.get("role") == "tool" and (message.get("name") or message.get("tool_name"))
    }
    if "catalog_lookup" not in observed:
        return _tool_response(
            call_id="call_catalog_1",
            name="catalog_lookup",
            arguments={"sku": "demo-laptop-13"},
            rationale="Need local catalog facts before remote calls.",
            prompt_tokens=_estimate_tokens(messages),
        )
    if "shipping_quote" not in observed:
        return _tool_response(
            call_id="call_shipping_1",
            name="shipping_quote",
            arguments={"sku": "demo-laptop-13", "destination": "Austin, TX"},
            rationale="Need carrier and ETA from the shipping API.",
            prompt_tokens=_estimate_tokens(messages),
        )
    if "policy_check" not in observed:
        return _tool_response(
            call_id="call_policy_1",
            name="policy_check",
            arguments={"sku": "demo-laptop-13", "customer_tier": "enterprise"},
            rationale="Need MCP policy rules before final recommendation.",
            prompt_tokens=_estimate_tokens(messages),
        )
    return _final_response(prompt_tokens=_estimate_tokens(messages))


def _tool_response(
    *,
    call_id: str,
    name: str,
    arguments: dict[str, Any],
    rationale: str,
    prompt_tokens: int,
) -> dict[str, Any]:
    return {
        "id": f"chatcmpl-{call_id}",
        "object": "chat.completion",
        "model": "mock-react-llm",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": rationale,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(arguments, sort_keys=True),
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 24, "total_tokens": prompt_tokens + 24},
    }


def _final_response(*, prompt_tokens: int) -> dict[str, Any]:
    content = (
        "The demo laptop can ship to Austin, TX by BlueLine Ground in 3 days for $18.75. "
        "Catalog inventory is available and enterprise policy allows shipment without manual approval."
    )
    return {
        "id": "chatcmpl-final",
        "object": "chat.completion",
        "model": "mock-react-llm",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": content},
            }
        ],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": 38, "total_tokens": prompt_tokens + 38},
    }


def _estimate_tokens(messages: list[dict[str, Any]]) -> int:
    serialized = json.dumps(messages, sort_keys=True)
    return max(8, len(serialized.split()) + len(serialized) // 24)


def start_mock_llm(sink: TelemetrySink) -> JsonService:
    return JsonService("mock-llm-provider", MockLLMHandler, sink).start()


def start_shipping_api(sink: TelemetrySink) -> JsonService:
    return JsonService("shipping-api", ShippingAPIHandler, sink).start()


class OllamaProxyHandler(BaseHTTPRequestHandler):
    server_version = "OllamaProxy/0.1"

    def do_POST(self) -> None:
        if self.path != "/api/chat":
            self.send_error(404)
            return
        tracer: Tracer = self.server.tracer  # type: ignore[attr-defined]
        parent = parse_traceparent(self.headers.get("traceparent"))
        raw_request = self._read_bytes()
        model = _safe_json(raw_request).get("model", "")
        upstream_base_url: str = self.server.upstream_base_url  # type: ignore[attr-defined]
        timeout_seconds: float = self.server.ollama_timeout_seconds  # type: ignore[attr-defined]
        with tracer.start_span(
            "POST /api/chat",
            kind=SPAN_KIND_SERVER,
            parent=parent,
            attributes={
                "http.request.method": "POST",
                "url.path": self.path,
                "network.protocol.name": "http",
                "server.address": "ollama-proxy",
                "gen_ai.system": "ollama",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": model,
            },
        ) as server_span:
            try:
                raw_response, status = self._forward_to_ollama(
                    tracer=tracer,
                    upstream_base_url=upstream_base_url,
                    body=raw_request,
                    timeout_seconds=timeout_seconds,
                    model=model,
                )
            except urllib.error.URLError as exc:
                server_span.set_attribute("error.type", exc.__class__.__name__)
                server_span.status_code = "STATUS_CODE_ERROR"
                server_span.status_message = str(exc)
                raw_response = json.dumps(
                    {
                        "error": (
                            "Ollama request failed. Make sure Ollama is running and the model is pulled. "
                            f"Upstream: {upstream_base_url}. Error: {exc}"
                        )
                    }
                ).encode("utf-8")
                self._write_bytes(502, raw_response)
                return
            body = _safe_json(raw_response)
            server_span.set_attribute("http.response.status_code", status)
            server_span.set_attribute("gen_ai.response.model", body.get("model", model))
            server_span.set_attribute("ollama.total_duration.ns", body.get("total_duration", 0))
            server_span.set_attribute("ollama.eval_count", body.get("eval_count", 0))
            self._write_bytes(status, raw_response)

    def _forward_to_ollama(
        self,
        *,
        tracer: Tracer,
        upstream_base_url: str,
        body: bytes,
        timeout_seconds: float,
        model: str,
    ) -> tuple[bytes, int]:
        url = f"{upstream_base_url}/api/chat"
        with tracer.start_span(
            "HTTP POST Ollama /api/chat",
            kind=SPAN_KIND_CLIENT,
            attributes={
                "http.request.method": "POST",
                "url.full": url,
                "network.protocol.name": "http",
                "server.address": upstream_base_url,
                "gen_ai.system": "ollama",
                "gen_ai.operation.name": "chat",
                "gen_ai.request.model": model,
            },
        ) as span:
            request = urllib.request.Request(
                url,
                data=body,
                headers={
                    "content-type": "application/json",
                    "traceparent": format_traceparent(span.context),
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                raw = response.read()
                span.set_attribute("http.response.status_code", response.status)
                return raw, response.status

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _read_bytes(self) -> bytes:
        length = int(self.headers.get("content-length", "0"))
        return self.rfile.read(length) if length else b"{}"

    def _write_bytes(self, status: int, payload: bytes) -> None:
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _safe_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode("utf-8") or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def start_ollama_proxy(sink: TelemetrySink, upstream_base_url: str, timeout_seconds: float = 120) -> JsonService:
    return OllamaProxyService(sink, upstream_base_url, timeout_seconds).start()
