from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol, Sequence


EXPECTED_CONTEXT = "kind-mcp-demo"
EXPECTED_NODE = "mcp-demo-control-plane"
APPLICATION_NAMESPACE = "agent-demo"
SHARED_NAMESPACE = "travel-demo"
DEFAULT_MODEL = "gemma4:12b"
DEFAULT_POD_OLLAMA_URL = "http://host.docker.internal:11434"
DEFAULT_PROBE_WORKLOAD = "deploy/travel-agent"


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandRunner(Protocol):
    def run(self, args: Sequence[str], *, timeout: float) -> CommandResult: ...


class SubprocessCommandRunner:
    def run(self, args: Sequence[str], *, timeout: float) -> CommandResult:
        try:
            completed = subprocess.run(
                list(args),
                capture_output=True,
                check=False,
                text=True,
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            return CommandResult(returncode=127, stderr=str(exc))
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout if isinstance(exc.stdout, str) else ""
            stderr = exc.stderr if isinstance(exc.stderr, str) else ""
            return CommandResult(returncode=124, stdout=stdout, stderr=stderr or f"timed out after {timeout:g}s")
        return CommandResult(completed.returncode, completed.stdout, completed.stderr)


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PreflightReport:
    mode: str
    checks: list[CheckResult]
    schema_version: str = "1.0"

    @property
    def ok(self) -> bool:
        return all(check.status != "FAIL" for check in self.checks)

    def to_dict(self) -> dict[str, Any]:
        counts = {status: 0 for status in ("PASS", "WARN", "FAIL", "SKIP")}
        for check in self.checks:
            counts[check.status] += 1
        return {
            "schema_version": self.schema_version,
            "mode": self.mode,
            "ok": self.ok,
            "summary": counts,
            "checks": [asdict(check) for check in self.checks],
        }


SERVICE_PORTS = {
    "jaeger": {4317, 4318, 16686},
    "prometheus": {9090},
    "loki": {3100},
    "grafana": {3000},
}

BACKEND_VERSIONS = {
    "jaeger": "2.14.1",
    "prometheus": "3.9.1",
    "loki": "3.6.3",
    "grafana": "12.3.1",
}

HEALTH_ENDPOINTS = {
    "jaeger": "/api/v1/namespaces/travel-demo/services/http:jaeger:16686/proxy/api/services",
    "prometheus": "/api/v1/namespaces/travel-demo/services/http:prometheus:9090/proxy/-/ready",
    "loki": "/api/v1/namespaces/travel-demo/services/http:loki:3100/proxy/loki/api/v1/status/buildinfo",
    "grafana": "/api/v1/namespaces/travel-demo/services/http:grafana:3000/proxy/api/health",
}


class EnvironmentPreflight:
    def __init__(
        self,
        runner: CommandRunner | None = None,
        *,
        expected_context: str = EXPECTED_CONTEXT,
        model: str = DEFAULT_MODEL,
        pod_ollama_url: str = DEFAULT_POD_OLLAMA_URL,
        probe_workload: str = DEFAULT_PROBE_WORKLOAD,
        command_timeout: float = 10,
        ollama_timeout: float = 240,
    ):
        self.runner = runner or SubprocessCommandRunner()
        self.expected_context = expected_context
        self.model = model
        self.pod_ollama_url = pod_ollama_url.rstrip("/")
        self.probe_workload = probe_workload
        self.command_timeout = command_timeout
        self.ollama_timeout = ollama_timeout

    def run(self, *, live: bool = False) -> PreflightReport:
        checks: list[CheckResult] = []
        context = self._command(["kubectl", "config", "current-context"])
        if context.returncode != 0:
            checks.append(self._command_failure("kubernetes.context", "cannot read the current kubectl context", context))
            checks.extend(self._skipped_cluster_checks(live, "kubectl context is unavailable"))
            return PreflightReport(mode="live" if live else "mock", checks=checks)

        actual_context = context.stdout.strip()
        if actual_context != self.expected_context:
            checks.append(
                CheckResult(
                    "kubernetes.context",
                    "FAIL",
                    f"expected {self.expected_context!r}, found {actual_context!r}",
                    {"expected": self.expected_context, "actual": actual_context},
                )
            )
            checks.extend(self._skipped_cluster_checks(live, "unsupported kubectl context"))
            return PreflightReport(mode="live" if live else "mock", checks=checks)

        checks.append(CheckResult("kubernetes.context", "PASS", f"using {actual_context}"))
        checks.extend(self._check_nodes())
        checks.extend(self._check_namespace())
        checks.extend(self._check_services())
        checks.extend(self._check_deployments())
        checks.extend(self._check_health())
        if live:
            checks.extend(self._check_ollama_from_pod())
        else:
            checks.append(CheckResult("ollama.live", "SKIP", "mock mode does not require Ollama"))
        return PreflightReport(mode="live" if live else "mock", checks=checks)

    def _check_nodes(self) -> list[CheckResult]:
        result, payload = self._kubectl_json("get", "nodes", "-o", "json")
        if payload is None:
            return [self._command_failure("kubernetes.node", "cannot list cluster nodes", result)]
        node = _find_named(payload.get("items", []), EXPECTED_NODE)
        if node is None:
            return [CheckResult("kubernetes.node", "FAIL", f"required node {EXPECTED_NODE!r} was not found")]
        ready = any(
            condition.get("type") == "Ready" and condition.get("status") == "True"
            for condition in node.get("status", {}).get("conditions", [])
        )
        if not ready:
            return [CheckResult("kubernetes.node", "FAIL", f"node {EXPECTED_NODE} is not ready")]
        version = node.get("status", {}).get("nodeInfo", {}).get("kubeletVersion", "unknown")
        return [CheckResult("kubernetes.node", "PASS", f"{EXPECTED_NODE} is ready ({version})")]

    def _check_namespace(self) -> list[CheckResult]:
        result, payload = self._kubectl_json("get", "namespace", APPLICATION_NAMESPACE, "-o", "json")
        if payload is None:
            return [self._command_failure("kubernetes.namespace", f"namespace {APPLICATION_NAMESPACE!r} is unavailable", result)]
        phase = payload.get("status", {}).get("phase")
        if phase != "Active":
            return [CheckResult("kubernetes.namespace", "FAIL", f"namespace {APPLICATION_NAMESPACE!r} is {phase or 'unknown'}")]
        return [CheckResult("kubernetes.namespace", "PASS", f"namespace {APPLICATION_NAMESPACE!r} is active")]

    def _check_services(self) -> list[CheckResult]:
        result, payload = self._kubectl_json("get", "services", "-n", SHARED_NAMESPACE, "-o", "json")
        if payload is None:
            return [self._command_failure("shared.services", "cannot list shared Services", result)]
        services = {item.get("metadata", {}).get("name"): item for item in payload.get("items", [])}
        checks: list[CheckResult] = []
        for name, required_ports in SERVICE_PORTS.items():
            service = services.get(name)
            if service is None:
                checks.append(CheckResult(f"service.{name}", "FAIL", f"Service {SHARED_NAMESPACE}/{name} is missing"))
                continue
            actual_ports = {port.get("port") for port in service.get("spec", {}).get("ports", [])}
            missing_ports = sorted(required_ports - actual_ports)
            if missing_ports:
                checks.append(
                    CheckResult(
                        f"service.{name}",
                        "FAIL",
                        f"Service {SHARED_NAMESPACE}/{name} is missing ports {missing_ports}",
                        {"required_ports": sorted(required_ports), "actual_ports": sorted(port for port in actual_ports if port)},
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        f"service.{name}",
                        "PASS",
                        f"Service {SHARED_NAMESPACE}/{name} exposes {sorted(required_ports)}",
                    )
                )
        return checks

    def _check_deployments(self) -> list[CheckResult]:
        result, payload = self._kubectl_json("get", "deployments", "-A", "-o", "json")
        if payload is None:
            return [self._command_failure("kubernetes.deployments", "cannot list Deployments", result)]
        deployments = {
            (item.get("metadata", {}).get("namespace"), item.get("metadata", {}).get("name")): item
            for item in payload.get("items", [])
        }
        checks = [
            self._deployment_check(deployments, SHARED_NAMESPACE, name, BACKEND_VERSIONS[name])
            for name in BACKEND_VERSIONS
        ]
        checks.append(self._deployment_check(deployments, "ingress-nginx", "ingress-nginx-controller"))
        checks.append(self._deployment_check(deployments, "kube-system", "coredns"))
        return checks

    def _deployment_check(
        self,
        deployments: dict[tuple[str | None, str | None], dict[str, Any]],
        namespace: str,
        name: str,
        expected_version: str | None = None,
    ) -> CheckResult:
        deployment = deployments.get((namespace, name))
        check_name = f"deployment.{namespace}.{name}"
        if deployment is None:
            return CheckResult(check_name, "FAIL", f"Deployment {namespace}/{name} is missing")
        desired = deployment.get("spec", {}).get("replicas", 1)
        available = deployment.get("status", {}).get("availableReplicas", 0)
        if available < desired:
            return CheckResult(check_name, "FAIL", f"Deployment {namespace}/{name} has {available}/{desired} available replicas")
        image = _first_container_image(deployment)
        if expected_version is None:
            return CheckResult(check_name, "PASS", f"Deployment {namespace}/{name} is ready", {"image": image})
        actual_version = _image_version(image)
        if actual_version == expected_version:
            return CheckResult(check_name, "PASS", f"Deployment {namespace}/{name} is ready ({actual_version})", {"image": image})
        if _major_version(actual_version) == _major_version(expected_version):
            return CheckResult(
                check_name,
                "WARN",
                f"Deployment {namespace}/{name} uses untested compatible version {actual_version}; baseline is {expected_version}",
                {"image": image, "expected_version": expected_version},
            )
        return CheckResult(
            check_name,
            "FAIL",
            f"Deployment {namespace}/{name} uses incompatible version {actual_version}; expected major {_major_version(expected_version)}",
            {"image": image, "expected_version": expected_version},
        )

    def _check_health(self) -> list[CheckResult]:
        checks: list[CheckResult] = []
        for name, path in HEALTH_ENDPOINTS.items():
            result = self._command(["kubectl", "get", "--raw", path])
            if result.returncode != 0:
                checks.append(self._command_failure(f"health.{name}", f"{name} health endpoint failed", result))
                continue
            valid, detail = _validate_health(name, result.stdout)
            checks.append(
                CheckResult(
                    f"health.{name}",
                    "PASS" if valid else "FAIL",
                    detail,
                )
            )
        return checks

    def _check_ollama_from_pod(self) -> list[CheckResult]:
        tags_result = self._pod_wget("/api/tags")
        if tags_result.returncode != 0:
            failed = self._command_failure(
                "ollama.pod_connectivity",
                f"cannot reach Ollama at {self.pod_ollama_url} from {SHARED_NAMESPACE}/{self.probe_workload}",
                tags_result,
            )
            return [
                failed,
                CheckResult("ollama.model", "SKIP", "Ollama is unreachable from the Pod network"),
                CheckResult("ollama.tool_call", "SKIP", "Ollama is unreachable from the Pod network"),
            ]
        try:
            tags = json.loads(tags_result.stdout)
        except json.JSONDecodeError as exc:
            return [
                CheckResult("ollama.pod_connectivity", "FAIL", f"Ollama returned invalid JSON: {exc}"),
                CheckResult("ollama.model", "SKIP", "model list is unavailable"),
                CheckResult("ollama.tool_call", "SKIP", "model list is unavailable"),
            ]

        checks = [
            CheckResult(
                "ollama.pod_connectivity",
                "PASS",
                f"Ollama is reachable from {SHARED_NAMESPACE}/{self.probe_workload}",
                {"url": self.pod_ollama_url},
            )
        ]
        model = next(
            (
                item
                for item in tags.get("models", [])
                if item.get("name") == self.model or item.get("model") == self.model
            ),
            None,
        )
        if model is None:
            available = sorted(item.get("name", "") for item in tags.get("models", []))
            checks.append(
                CheckResult(
                    "ollama.model",
                    "FAIL",
                    f"required Ollama model {self.model!r} is not installed",
                    {"available_models": available},
                )
            )
            checks.append(CheckResult("ollama.tool_call", "SKIP", "required model is unavailable"))
            return checks

        capabilities = model.get("capabilities", [])
        if "tools" not in capabilities:
            checks.append(
                CheckResult(
                    "ollama.model",
                    "FAIL",
                    f"model {self.model!r} does not declare tool capability",
                    {"capabilities": capabilities},
                )
            )
            checks.append(CheckResult("ollama.tool_call", "SKIP", "model does not declare tool capability"))
            return checks
        checks.append(
            CheckResult(
                "ollama.model",
                "PASS",
                f"model {self.model!r} is installed and declares tool capability",
                {"capabilities": capabilities},
            )
        )

        request = {
            "model": self.model,
            "stream": False,
            "think": False,
            "messages": [
                {
                    "role": "user",
                    "content": "Call lookup_temperature for Austin now. Use the tool instead of answering directly.",
                }
            ],
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "lookup_temperature",
                        "description": "Return a demo temperature for a city.",
                        "parameters": {
                            "type": "object",
                            "properties": {"city": {"type": "string"}},
                            "required": ["city"],
                        },
                    },
                }
            ],
            "options": {"temperature": 0},
        }
        tool_result = self._pod_wget("/api/chat", payload=request)
        if tool_result.returncode != 0:
            checks.append(self._command_failure("ollama.tool_call", "Ollama tool-call request failed", tool_result))
            return checks
        try:
            response = json.loads(tool_result.stdout)
            tool_calls = response.get("message", {}).get("tool_calls", [])
            names = [call.get("function", {}).get("name") for call in tool_calls]
        except (json.JSONDecodeError, AttributeError) as exc:
            checks.append(CheckResult("ollama.tool_call", "FAIL", f"Ollama returned an invalid tool-call response: {exc}"))
            return checks
        if "lookup_temperature" not in names:
            checks.append(
                CheckResult(
                    "ollama.tool_call",
                    "FAIL",
                    f"model {self.model!r} did not emit the requested structured tool call",
                    {"reported_tools": names, "response_message": response.get("message", {})},
                )
            )
            return checks
        checks.append(
            CheckResult(
                "ollama.tool_call",
                "PASS",
                f"model {self.model!r} emitted a structured lookup_temperature call",
            )
        )
        return checks

    def _pod_wget(self, path: str, *, payload: dict[str, Any] | None = None) -> CommandResult:
        args = [
            "kubectl",
            "exec",
            "-n",
            SHARED_NAMESPACE,
            self.probe_workload,
            "--",
            "wget",
            "-qO-",
            "-T",
            str(max(1, int(self.ollama_timeout))),
        ]
        if payload is not None:
            args.extend(["--header=Content-Type: application/json", f"--post-data={json.dumps(payload, separators=(',', ':'))}"])
        args.append(f"{self.pod_ollama_url}{path}")
        return self._command(args, timeout=self.ollama_timeout + 10)

    def _kubectl_json(self, *args: str) -> tuple[CommandResult, dict[str, Any] | None]:
        result = self._command(["kubectl", *args])
        if result.returncode != 0:
            return result, None
        try:
            return result, json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            return CommandResult(1, result.stdout, f"invalid kubectl JSON: {exc}"), None

    def _command(self, args: Sequence[str], *, timeout: float | None = None) -> CommandResult:
        return self.runner.run(args, timeout=timeout or self.command_timeout)

    @staticmethod
    def _command_failure(name: str, message: str, result: CommandResult) -> CheckResult:
        error = (result.stderr or result.stdout).strip()
        return CheckResult(name, "FAIL", f"{message}: {error or f'command exited {result.returncode}'}")

    @staticmethod
    def _skipped_cluster_checks(live: bool, reason: str) -> list[CheckResult]:
        names = ["kubernetes.node", "kubernetes.namespace", "shared.services", "shared.deployments", "shared.health"]
        if live:
            names.append("ollama.live")
        else:
            names.append("ollama.live")
        return [CheckResult(name, "SKIP", reason) for name in names]


def format_report(report: PreflightReport) -> str:
    lines = [f"Environment preflight ({report.mode} mode): {'PASS' if report.ok else 'FAIL'}"]
    for check in report.checks:
        lines.append(f"{check.status:4}  {check.name}: {check.message}")
    summary = report.to_dict()["summary"]
    lines.append(
        "Summary: "
        + ", ".join(f"{status.lower()}={summary[status]}" for status in ("PASS", "WARN", "FAIL", "SKIP"))
    )
    return "\n".join(lines)


def _find_named(items: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((item for item in items if item.get("metadata", {}).get("name") == name), None)


def _first_container_image(deployment: dict[str, Any]) -> str:
    containers = deployment.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    return containers[0].get("image", "unknown") if containers else "unknown"


def _image_version(image: str) -> str:
    without_digest = image.split("@", 1)[0]
    final_segment = without_digest.rsplit("/", 1)[-1]
    if ":" not in final_segment:
        return "unknown"
    return final_segment.rsplit(":", 1)[1].lstrip("v")


def _major_version(version: str) -> str:
    return version.lstrip("v").split(".", 1)[0]


def _validate_health(name: str, body: str) -> tuple[bool, str]:
    try:
        if name == "prometheus":
            valid = "ready" in body.lower()
            return valid, "Prometheus reports ready" if valid else "Prometheus readiness response is invalid"
        payload = json.loads(body)
        if name == "jaeger":
            valid = isinstance(payload.get("data"), list)
            return valid, "Jaeger query API responds" if valid else "Jaeger query API response is invalid"
        if name == "loki":
            version = payload.get("version")
            return bool(version), f"Loki build API responds ({version})" if version else "Loki build response has no version"
        if name == "grafana":
            valid = payload.get("database") == "ok"
            return valid, "Grafana reports a healthy database" if valid else "Grafana database health is not ok"
    except json.JSONDecodeError as exc:
        return False, f"{name} returned invalid health JSON: {exc}"
    return False, f"no health validator is defined for {name}"


def preflight_from_environment(
    *,
    model: str | None = None,
    pod_ollama_url: str | None = None,
    probe_workload: str | None = None,
    command_timeout: float = 10,
    ollama_timeout: float = 240,
) -> EnvironmentPreflight:
    return EnvironmentPreflight(
        model=model or os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL),
        pod_ollama_url=pod_ollama_url or os.environ.get("TOOL_DEMO_POD_OLLAMA_URL", DEFAULT_POD_OLLAMA_URL),
        probe_workload=probe_workload or os.environ.get("TOOL_DEMO_PREFLIGHT_PROBE_WORKLOAD", DEFAULT_PROBE_WORKLOAD),
        command_timeout=command_timeout,
        ollama_timeout=ollama_timeout,
    )
