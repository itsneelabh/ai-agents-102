from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tool_calling_demo.demo import run_demo
from tool_calling_demo.llm import normalize_ollama_messages, parse_ollama_response
from tool_calling_demo.telemetry import (
    TraceContext,
    format_traceparent,
    otlp_traces_endpoint_from_env,
    parse_otlp_headers,
    parse_traceparent,
    resource_attributes_from_env,
)


class TraceContextTests(unittest.TestCase):
    def test_traceparent_round_trip(self) -> None:
        context = TraceContext(trace_id="1" * 32, span_id="2" * 16)
        self.assertEqual(parse_traceparent(format_traceparent(context)), context)

    def test_traceparent_rejects_invalid_values(self) -> None:
        self.assertIsNone(parse_traceparent("nope"))
        self.assertIsNone(parse_traceparent("00-" + "0" * 32 + "-" + "1" * 16 + "-01"))

    def test_otlp_endpoint_from_base_env(self) -> None:
        with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318"}, clear=True):
            self.assertEqual(otlp_traces_endpoint_from_env(), "http://collector:4318/v1/traces")

    def test_otlp_endpoint_prefers_traces_env(self) -> None:
        with patch.dict(
            os.environ,
            {
                "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector:4318",
                "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": "http://collector:4318/custom/traces",
            },
            clear=True,
        ):
            self.assertEqual(otlp_traces_endpoint_from_env(), "http://collector:4318/custom/traces")

    def test_parse_otlp_headers(self) -> None:
        self.assertEqual(parse_otlp_headers("authorization=Bearer abc,x-demo=true"), {"authorization": "Bearer abc", "x-demo": "true"})

    def test_resource_attributes_from_env(self) -> None:
        with patch.dict(
            os.environ,
            {
                "HOSTNAME": "pod-1",
                "POD_NAMESPACE": "agent-demo",
                "OTEL_RESOURCE_ATTRIBUTES": "service.namespace=agent-demo,demo.name=agent-tool-calling",
            },
            clear=True,
        ):
            keys = {item["key"] for item in resource_attributes_from_env()}
            self.assertIn("k8s.pod.name", keys)
            self.assertIn("k8s.namespace.name", keys)
            self.assertIn("service.namespace", keys)


class DemoTests(unittest.TestCase):
    def test_run_demo_exports_cross_boundary_spans(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result, paths = run_demo(Path(tmp))
            self.assertEqual(result.tool_calls, 3)
            traces = json.loads(paths["traces"].read_text(encoding="utf-8"))
            spans = []
            for resource in traces["resourceSpans"]:
                service_name = next(
                    attr["value"]["stringValue"]
                    for attr in resource["resource"]["attributes"]
                    if attr["key"] == "service.name"
                )
                for scope in resource["scopeSpans"]:
                    for span in scope["spans"]:
                        span["service.name"] = service_name
                        spans.append(span)

            names = {span["name"] for span in spans}
            self.assertIn("agent.run", names)
            self.assertIn("llm.reason", names)
            self.assertIn("POST /v1/chat/completions", names)
            self.assertIn("tool.internal catalog_lookup", names)
            self.assertIn("HTTP POST /v1/shipping/quote", names)
            self.assertIn("POST /v1/shipping/quote", names)
            self.assertIn("mcp.client tools/call policy_check", names)
            self.assertIn("mcp.server tools/call policy_check", names)
            self.assertTrue(paths["viewer"].exists())

            trace_ids = {span["traceId"] for span in spans}
            self.assertEqual(len(trace_ids), 1)
            services = {span["service.name"] for span in spans}
            self.assertEqual(
                services,
                {"react-agent", "mock-llm-provider", "shipping-api", "policy-mcp-server"},
            )


class OllamaClientTests(unittest.TestCase):
    def test_parse_ollama_tool_call_response(self) -> None:
        result = parse_ollama_response(
            {
                "model": "llama3.2",
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "function": {
                                "name": "catalog_lookup",
                                "arguments": {"sku": "demo-laptop-13"},
                            }
                        }
                    ],
                },
                "done": True,
                "prompt_eval_count": 122,
                "eval_count": 33,
            },
            iteration=2,
        )
        self.assertEqual(result.finish_reason, "tool_calls")
        self.assertEqual(result.usage["total_tokens"], 155)
        self.assertEqual(result.tool_calls[0].name, "catalog_lookup")
        self.assertEqual(result.tool_calls[0].arguments, {"sku": "demo-laptop-13"})
        self.assertEqual(result.tool_calls[0].id, "ollama_call_2_1_catalog_lookup")

    def test_normalize_tool_observation_for_ollama(self) -> None:
        messages = normalize_ollama_messages(
            [
                {"role": "user", "content": "hello"},
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "catalog_lookup",
                                "arguments": "{\"sku\":\"demo-laptop-13\"}",
                            },
                        }
                    ],
                },
                {
                    "role": "tool",
                    "name": "catalog_lookup",
                    "tool_call_id": "call_1",
                    "content": "{\"available_units\":42}",
                },
            ]
        )
        self.assertEqual(messages[1]["tool_calls"][0]["function"]["arguments"], {"sku": "demo-laptop-13"})
        self.assertEqual(messages[2], {"role": "tool", "content": "{\"available_units\":42}", "tool_name": "catalog_lookup"})


if __name__ == "__main__":
    unittest.main()
