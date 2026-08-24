from __future__ import annotations

import json
import unittest
from collections.abc import Callable, Sequence

from tool_calling_demo.preflight import CommandResult, EnvironmentPreflight


class FakeRunner:
    def __init__(self, handler: Callable[[tuple[str, ...]], CommandResult]):
        self.handler = handler
        self.calls: list[tuple[str, ...]] = []

    def run(self, args: Sequence[str], *, timeout: float) -> CommandResult:
        command = tuple(args)
        self.calls.append(command)
        return self.handler(command)


def json_result(payload: object) -> CommandResult:
    return CommandResult(0, json.dumps(payload), "")


def deployment(namespace: str, name: str, image: str, *, desired: int = 1, available: int = 1) -> dict[str, object]:
    return {
        "metadata": {"namespace": namespace, "name": name},
        "spec": {
            "replicas": desired,
            "template": {"spec": {"containers": [{"name": name, "image": image}]}},
        },
        "status": {"availableReplicas": available},
    }


def healthy_responses(*, jaeger_ports: list[int] | None = None) -> dict[tuple[str, ...], CommandResult]:
    services = [
        {"metadata": {"name": "jaeger"}, "spec": {"ports": [{"port": port} for port in (jaeger_ports or [4317, 4318, 16686])]}},
        {"metadata": {"name": "prometheus"}, "spec": {"ports": [{"port": 9090}]}},
        {"metadata": {"name": "loki"}, "spec": {"ports": [{"port": 3100}]}},
        {"metadata": {"name": "grafana"}, "spec": {"ports": [{"port": 3000}]}},
    ]
    deployments = [
        deployment("travel-demo", "jaeger", "jaegertracing/jaeger:2.14.1"),
        deployment("travel-demo", "prometheus", "prom/prometheus:v3.9.1"),
        deployment("travel-demo", "loki", "grafana/loki:3.6.3"),
        deployment("travel-demo", "grafana", "grafana/grafana:12.3.1"),
        deployment("ingress-nginx", "ingress-nginx-controller", "registry.k8s.io/ingress-nginx/controller:v1.14.1"),
        deployment("kube-system", "coredns", "registry.k8s.io/coredns/coredns:v1.12.1", desired=2, available=2),
    ]
    responses = {
        ("kubectl", "config", "current-context"): CommandResult(0, "kind-mcp-demo\n", ""),
        ("kubectl", "get", "nodes", "-o", "json"): json_result(
            {
                "items": [
                    {
                        "metadata": {"name": "mcp-demo-control-plane"},
                        "status": {
                            "conditions": [{"type": "Ready", "status": "True"}],
                            "nodeInfo": {"kubeletVersion": "v1.34.3"},
                        },
                    }
                ]
            }
        ),
        ("kubectl", "get", "namespace", "agent-demo", "-o", "json"): json_result({"status": {"phase": "Active"}}),
        ("kubectl", "get", "services", "-n", "travel-demo", "-o", "json"): json_result({"items": services}),
        ("kubectl", "get", "deployments", "-A", "-o", "json"): json_result({"items": deployments}),
        (
            "kubectl",
            "get",
            "--raw",
            "/api/v1/namespaces/travel-demo/services/http:jaeger:16686/proxy/api/services",
        ): json_result({"data": ["jaeger"]}),
        (
            "kubectl",
            "get",
            "--raw",
            "/api/v1/namespaces/travel-demo/services/http:prometheus:9090/proxy/-/ready",
        ): CommandResult(0, "Prometheus Server is Ready.\n", ""),
        (
            "kubectl",
            "get",
            "--raw",
            "/api/v1/namespaces/travel-demo/services/http:loki:3100/proxy/loki/api/v1/status/buildinfo",
        ): json_result({"version": "3.6.3"}),
        (
            "kubectl",
            "get",
            "--raw",
            "/api/v1/namespaces/travel-demo/services/http:grafana:3000/proxy/api/health",
        ): json_result({"database": "ok", "version": "12.3.1"}),
    }
    return responses


class EnvironmentPreflightTests(unittest.TestCase):
    def test_mock_mode_passes_healthy_baseline_without_ollama(self) -> None:
        responses = healthy_responses()
        runner = FakeRunner(lambda command: responses.get(command, CommandResult(127, "", f"unexpected: {command}")))

        report = EnvironmentPreflight(runner).run()

        self.assertTrue(report.ok)
        self.assertFalse(any(check.status == "FAIL" for check in report.checks))
        ollama = next(check for check in report.checks if check.name == "ollama.live")
        self.assertEqual(ollama.status, "SKIP")

    def test_wrong_context_fails_and_does_not_query_cluster_resources(self) -> None:
        runner = FakeRunner(lambda command: CommandResult(0, "kind-perf\n", ""))

        report = EnvironmentPreflight(runner).run(live=True)

        self.assertFalse(report.ok)
        self.assertEqual(runner.calls, [("kubectl", "config", "current-context")])
        self.assertEqual(report.checks[0].name, "kubernetes.context")
        self.assertEqual(report.checks[0].status, "FAIL")
        self.assertTrue(all(check.status == "SKIP" for check in report.checks[1:]))

    def test_missing_required_service_port_fails(self) -> None:
        responses = healthy_responses(jaeger_ports=[4317, 16686])
        runner = FakeRunner(lambda command: responses.get(command, CommandResult(127, "", f"unexpected: {command}")))

        report = EnvironmentPreflight(runner).run()

        self.assertFalse(report.ok)
        jaeger = next(check for check in report.checks if check.name == "service.jaeger")
        self.assertEqual(jaeger.status, "FAIL")
        self.assertIn("4318", jaeger.message)

    def test_live_mode_verifies_model_and_real_tool_call(self) -> None:
        responses = healthy_responses()

        def handler(command: tuple[str, ...]) -> CommandResult:
            if command in responses:
                return responses[command]
            if command[-1] == "http://host.docker.internal:11434/api/tags":
                return json_result(
                    {
                        "models": [
                            {
                                "name": "gemma4:12b",
                                "model": "gemma4:12b",
                                "capabilities": ["completion", "tools", "thinking"],
                            }
                        ]
                    }
                )
            if command[-1] == "http://host.docker.internal:11434/api/chat":
                return json_result(
                    {
                        "model": "gemma4:12b",
                        "message": {
                            "role": "assistant",
                            "tool_calls": [{"function": {"name": "lookup_temperature", "arguments": {"city": "Austin"}}}],
                        },
                    }
                )
            return CommandResult(127, "", f"unexpected: {command}")

        report = EnvironmentPreflight(FakeRunner(handler)).run(live=True)

        self.assertTrue(report.ok)
        statuses = {check.name: check.status for check in report.checks}
        self.assertEqual(statuses["ollama.pod_connectivity"], "PASS")
        self.assertEqual(statuses["ollama.model"], "PASS")
        self.assertEqual(statuses["ollama.tool_call"], "PASS")


if __name__ == "__main__":
    unittest.main()
