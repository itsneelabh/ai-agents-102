#!/usr/bin/env python3
"""Minimal lifecycle helper for the public local demo.

This script intentionally does not install host software. It validates the
documented prerequisites, creates only the demo's kind cluster, deploys the
checked-in resources, and exercises the deterministic walkthroughs.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Sequence


ROOT = Path(__file__).resolve().parents[1]
CLUSTER_NAME = os.environ.get("DEMO_CLUSTER_NAME", "mcp-demo")
CONTEXT = f"kind-{CLUSTER_NAME}"
LOCAL_KUSTOMIZATION = ROOT / "k8s" / "local"
STATELESS_ROOT = ROOT / "mcp-stateless-demo"
MANAGED_ANNOTATION = "tool-calling-demo.local/managed-by"
MANAGED_VALUE = "scripts-demo-py"
IMAGE_BUILDS = (
    (
        "tool-calling-demo:local",
        ROOT / "Dockerfile",
        ROOT,
    ),
    (
        "mcp-legacy-server:local",
        STATELESS_ROOT / "server-v1" / "Dockerfile",
        STATELESS_ROOT,
    ),
    (
        "mcp-stateless-server:local",
        STATELESS_ROOT / "server-v2" / "Dockerfile",
        STATELESS_ROOT,
    ),
    (
        "mcp-protocol-agent:local",
        STATELESS_ROOT / "agent-v2" / "Dockerfile",
        STATELESS_ROOT,
    ),
)
URLS = {
    "MCP Protocol Evolution": "http://mcp-scale.localtest.me:8080",
    "Tool Calling Basics": "http://tool-calling.localtest.me:8081",
    "MCP Operations": "http://mcp-ops.localtest.me:8082",
    "Jaeger": "http://jaeger.localtest.me:16686",
}
APPLICATION_DEPLOYMENTS = (
    ("agent-demo", "shipping-api"),
    ("agent-demo", "tool-calling-agent"),
    ("agent-demo", "ops-mcp-server"),
    ("agent-demo", "mcp-ops-agent"),
    ("mcp-stateless-demo", "ops-mcp-legacy"),
    ("mcp-stateless-demo", "ops-mcp-stateless"),
    ("mcp-stateless-demo", "mcp-protocol-agent"),
)


class DemoError(RuntimeError):
    """A user-actionable lifecycle failure."""


def command_text(command: Sequence[str]) -> str:
    return shlex.join(str(part) for part in command)


def run(
    command: Sequence[str],
    *,
    capture: bool = False,
    quiet: bool = False,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    if not quiet:
        print(f"+ {command_text(command)}")
    completed = subprocess.run(
        [str(part) for part in command],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE if capture or quiet else None,
        stderr=subprocess.PIPE if capture or quiet else None,
        check=False,
    )
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "").strip()
        suffix = f"\n{details}" if details else ""
        raise DemoError(f"command failed: {command_text(command)}{suffix}")
    return completed


def probe(command: Sequence[str], *, timeout: float = 15) -> tuple[bool, str]:
    try:
        completed = subprocess.run(
            [str(part) for part in command],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    output = (completed.stdout or "").strip()
    return completed.returncode == 0, output


def first_line(value: str) -> str:
    return next((line.strip() for line in value.splitlines() if line.strip()), "available")


def last_line(value: str) -> str:
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    return lines[-1] if lines else "unavailable"


def find_runtime() -> tuple[str | None, str]:
    requested = os.environ.get("DEMO_CONTAINER_RUNTIME", "").strip()
    candidates = [requested] if requested else ["docker", "podman"]
    installed: list[str] = []
    failures: list[str] = []
    for candidate in candidates:
        if not candidate or shutil.which(candidate) is None:
            continue
        installed.append(candidate)
        ok, output = probe([candidate, "info"])
        if ok:
            return candidate, first_line(output)
        failures.append(f"{candidate}: {last_line(output)}")
    if installed:
        return None, "; ".join(failures)
    return None, "no supported runtime executable found"


def check_prerequisites() -> bool:
    print("Local demo prerequisite check\n")
    ok = True

    if sys.version_info >= (3, 11):
        print(f"PASS  Python {sys.version.split()[0]}")
    else:
        print(f"FAIL  Python {sys.version.split()[0]} (3.11 or newer is required)")
        ok = False

    for executable, version_command in (
        ("kind", ["kind", "version"]),
        ("kubectl", ["kubectl", "version", "--client"]),
    ):
        if shutil.which(executable) is None:
            print(f"FAIL  {executable} executable not found")
            ok = False
            continue
        passed, output = probe(version_command)
        if passed:
            print(f"PASS  {first_line(output)}")
        else:
            print(f"FAIL  {executable}: {first_line(output)}")
            ok = False

    runtime, detail = find_runtime()
    if runtime:
        qualifier = "tested path" if runtime == "docker" else "compatibility path"
        print(f"PASS  {runtime} runtime reachable ({qualifier})")
    else:
        print(f"FAIL  container runtime unavailable: {detail}")
        ok = False

    if shutil.which("ollama") is None:
        print("SKIP  Ollama not found (optional; deterministic mode remains available)")
    else:
        try:
            body = request_json("http://127.0.0.1:11434/api/tags", timeout=2)
            models = {
                item.get("name") or item.get("model")
                for item in body.get("models", [])
                if isinstance(item, dict)
            }
            if "gemma4:12b" in models:
                print("PASS  Ollama is reachable and gemma4:12b is installed")
            else:
                print("SKIP  Ollama is reachable; gemma4:12b is not installed")
        except DemoError:
            print("SKIP  Ollama executable exists but its local API is unavailable")

    if shutil.which("kind") is not None and not cluster_exists():
        occupied = [port for port in (8080, 8081, 8082, 16686) if not port_available(port)]
        if occupied:
            print(f"FAIL  localhost ports already in use: {', '.join(map(str, occupied))}")
            ok = False
        else:
            print("PASS  localhost ports 8080, 8081, 8082, and 16686 are available")

    if not ok:
        print("\nInstall or start the missing prerequisites, then run the check again.")
    else:
        print("\nRequired prerequisites are ready. This script did not install anything.")
    return ok


def cluster_exists() -> bool:
    if shutil.which("kind") is None:
        return False
    passed, output = probe(["kind", "get", "clusters"], timeout=30)
    return passed and CLUSTER_NAME in {line.strip() for line in output.splitlines()}


def cluster_is_managed() -> bool:
    if not cluster_exists():
        return False
    passed, output = probe(
        ["kubectl", "--context", CONTEXT, "get", "namespace", "kube-system", "-o", "json"]
    )
    if not passed:
        return False
    try:
        body = json.loads(output)
    except json.JSONDecodeError:
        return False
    annotations = (body.get("metadata") or {}).get("annotations") or {}
    return annotations.get(MANAGED_ANNOTATION) == MANAGED_VALUE


def port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as client:
        client.settimeout(0.5)
        return client.connect_ex(("127.0.0.1", port)) != 0


def require_cluster() -> None:
    if not cluster_exists():
        raise DemoError(f"kind cluster {CLUSTER_NAME!r} does not exist; run 'demo.py up' first")


def print_urls() -> None:
    print("\nDemo URLs")
    for label, url in URLS.items():
        print(f"  {label:<21} {url}")


def build_images(runtime: str) -> None:
    for image, dockerfile, context in IMAGE_BUILDS:
        run([runtime, "build", "-f", str(dockerfile), "-t", image, str(context)])


def load_images() -> None:
    for image, _, _ in IMAGE_BUILDS:
        run(["kind", "load", "docker-image", image, "--name", CLUSTER_NAME])


def migrate_previous_local_services() -> None:
    previous_default, _ = probe(
        [
            "kubectl",
            "--context",
            CONTEXT,
            "get",
            "service",
            "tool-calling-agent",
            "-n",
            "agent-demo",
            "-o",
            "jsonpath={.spec.ports[0].nodePort}",
        ]
    )
    protocol_ui, _ = probe(
        [
            "kubectl",
            "--context",
            CONTEXT,
            "get",
            "service",
            "mcp-protocol-agent",
            "-n",
            "mcp-stateless-demo",
        ]
    )
    if not previous_default or protocol_ui:
        return
    print("\nMigrating the managed cluster to the protocol evolution default UI.")
    run(
        [
            "kubectl",
            "--context",
            CONTEXT,
            "delete",
            "service",
            "tool-calling-agent",
            "mcp-ops-agent",
            "ops-mcp-server",
            "-n",
            "agent-demo",
            "--ignore-not-found",
        ]
    )


def up() -> None:
    if not check_prerequisites():
        raise DemoError("prerequisite check failed")
    runtime, _ = find_runtime()
    if runtime is None:
        raise DemoError("no reachable container runtime")

    reusing_cluster = cluster_exists()
    if reusing_cluster:
        if not cluster_is_managed():
            raise DemoError(
                f"kind cluster {CLUSTER_NAME!r} already exists but was not created by this helper; "
                "choose another DEMO_CLUSTER_NAME or remove it explicitly"
            )
        print(f"\nReusing managed kind cluster {CLUSTER_NAME!r}.")
    else:
        run(
            [
                "kind",
                "create",
                "cluster",
                "--name",
                CLUSTER_NAME,
                "--config",
                str(LOCAL_KUSTOMIZATION / "kind-config.yaml"),
            ]
        )
        run(
            [
                "kubectl",
                "--context",
                CONTEXT,
                "annotate",
                "namespace",
                "kube-system",
                f"{MANAGED_ANNOTATION}={MANAGED_VALUE}",
                "--overwrite",
            ]
        )

    if reusing_cluster:
        migrate_previous_local_services()
    build_images(runtime)
    load_images()
    run(["kubectl", "--context", CONTEXT, "apply", "-k", str(LOCAL_KUSTOMIZATION)])

    if reusing_cluster:
        print("\nRestarting application workloads to use the rebuilt local image.")
        for namespace, deployment in APPLICATION_DEPLOYMENTS:
            run(
                [
                    "kubectl",
                    "--context",
                    CONTEXT,
                    "rollout",
                    "restart",
                    f"deployment/{deployment}",
                    "-n",
                    namespace,
                ]
            )

    rollouts = (
        ("travel-demo", "jaeger"),
        ("agent-demo", "otel-collector"),
        ("agent-demo", "shipping-api"),
        ("agent-demo", "tool-calling-agent"),
        ("agent-demo", "ops-mcp-server"),
        ("agent-demo", "mcp-ops-agent"),
        ("mcp-stateless-demo", "ops-mcp-legacy"),
        ("mcp-stateless-demo", "ops-mcp-stateless"),
        ("mcp-stateless-demo", "mcp-protocol-agent"),
    )
    for namespace, deployment in rollouts:
        run(
            [
                "kubectl",
                "--context",
                CONTEXT,
                "rollout",
                "status",
                f"deployment/{deployment}",
                "-n",
                namespace,
                "--timeout=240s",
            ]
        )
    print_urls()
    print("\nRun 'python3 scripts/demo.py smoke-test' before presenting.")


def status() -> None:
    require_cluster()
    for namespace in ("mcp-stateless-demo", "agent-demo", "travel-demo"):
        run(
            [
                "kubectl",
                "--context",
                CONTEXT,
                "get",
                "deployments,pods,services",
                "-n",
                namespace,
            ]
        )
    print_urls()


def request_json(
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout: float = 10,
) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"content-type": "application/json"} if data is not None else {}
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
    except (OSError, urllib.error.HTTPError, urllib.error.URLError) as exc:
        raise DemoError(f"request failed: {url}: {exc}") from exc
    try:
        decoded = json.loads(body)
    except json.JSONDecodeError as exc:
        raise DemoError(f"expected JSON from {url}") from exc
    if not isinstance(decoded, dict):
        raise DemoError(f"expected a JSON object from {url}")
    return decoded


def wait_for_json(url: str, *, timeout: float = 180) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_error = "not attempted"
    while time.monotonic() < deadline:
        try:
            return request_json(url, timeout=5)
        except DemoError as exc:
            last_error = str(exc)
            time.sleep(2)
    raise DemoError(f"timed out waiting for {url}: {last_error}")


def run_mock(base_url: str, question: str, *, protocol: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"question": question, "mode": "mock"}
    if protocol is not None:
        payload["protocol"] = protocol
    created = request_json(
        f"{base_url}/api/runs",
        payload=payload,
        timeout=15,
    )
    run_id = created.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise DemoError(f"{base_url} did not return a run_id")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        record = request_json(f"{base_url}/api/runs/{run_id}", timeout=10)
        state = record.get("status")
        if state == "completed":
            return record
        if state in {"failed", "cancelled"}:
            raise DemoError(f"mock run {run_id} ended in {state}: {record.get('error')}")
        time.sleep(1)
    raise DemoError(f"mock run {run_id} did not complete within 180 seconds")


def wait_for_trace(trace_id: str, *, timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            body = request_json(f"http://127.0.0.1:16686/api/traces/{trace_id}", timeout=10)
            if body.get("data"):
                return
        except DemoError:
            pass
        time.sleep(1)
    raise DemoError(f"trace {trace_id} did not arrive in Jaeger within {int(timeout)} seconds")


def smoke_test() -> None:
    require_cluster()
    checks = {
        "MCP Protocol Evolution": "http://127.0.0.1:8080/health/ready",
        "Tool Calling Basics": "http://127.0.0.1:8081/health/ready",
        "MCP Operations": "http://127.0.0.1:8082/health/ready",
        "Jaeger": "http://127.0.0.1:16686/api/services",
    }
    for label, url in checks.items():
        wait_for_json(url)
        print(f"PASS  {label} endpoint")

    question = (
        "Inspect the namespace and verify the stateless MCP server deployment specifically. "
        "Check Pod health and restarts only for the ops-mcp-stateless application; "
        "ignore the legacy server and agent."
    )
    records = []
    for protocol, version in (("legacy", "2025-11-25"), ("stateless", "2026-07-28")):
        record = run_mock("http://127.0.0.1:8080", question, protocol=protocol)
        if record.get("tool_calls") != 2:
            raise DemoError(
                f"{protocol} walkthrough used {record.get('tool_calls')} tools; expected 2"
            )
        if record.get("negotiated_version") != version:
            raise DemoError(
                f"{protocol} walkthrough negotiated {record.get('negotiated_version')}; expected {version}"
            )
        records.append(record)
        print(f"PASS  {protocol} protocol walkthrough ({record['trace_id']})")

    for record in records:
        wait_for_trace(str(record["trace_id"]))
    print("PASS  both protocol traces reached Jaeger")
    print("\nThe deterministic presentation path is ready.")


def verify(full: bool) -> None:
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONPATH"] = str(ROOT / "src")
    run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        env=environment,
    )

    common_environment = os.environ.copy()
    common_environment["PYTHONDONTWRITEBYTECODE"] = "1"
    common_environment["PYTHONPATH"] = str(ROOT / "mcp-stateless-demo" / "common")
    run(
        [
            sys.executable,
            "-m",
            "unittest",
            "discover",
            "-s",
            "mcp-stateless-demo/common/tests",
            "-v",
        ],
        env=common_environment,
    )

    if shutil.which("kubectl") is None:
        raise DemoError("kubectl is required to render the local Kubernetes manifests")
    run(["kubectl", "kustomize", str(LOCAL_KUSTOMIZATION)], quiet=True)
    print("PASS  local Kubernetes manifests render successfully")

    if full:
        runtime, detail = find_runtime()
        if runtime is None:
            raise DemoError(f"full verification requires a reachable container runtime: {detail}")
        build_images(runtime)
        print("PASS  all application images build successfully")

    print("\nLocal verification passed.")


def down(*, force: bool = False) -> None:
    if not cluster_exists():
        print(f"kind cluster {CLUSTER_NAME!r} does not exist; nothing to remove.")
        return
    if not force and not cluster_is_managed():
        raise DemoError(
            f"refusing to delete unmarked cluster {CLUSTER_NAME!r}; "
            "use 'demo.py down --force' only after verifying the target"
        )
    run(["kind", "delete", "cluster", "--name", CLUSTER_NAME])
    print(f"Removed the disposable kind cluster {CLUSTER_NAME!r}.")


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Check prerequisites and manage the repository's disposable local demo cluster."
    )
    commands = root.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="check host prerequisites without changing anything")
    commands.add_parser("up", help="create or update the local demo cluster")
    commands.add_parser("status", help="show demo workloads and URLs")
    commands.add_parser("smoke-test", help="run both deterministic MCP protocol paths")
    verification = commands.add_parser("verify", help="run repository checks locally")
    verification.add_argument("--full", action="store_true", help="also build all application images")
    removal = commands.add_parser("down", help=f"delete only the disposable {CLUSTER_NAME!r} kind cluster")
    removal.add_argument("--force", action="store_true", help="allow deletion when the helper marker is absent")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "check":
            return 0 if check_prerequisites() else 1
        if args.command == "up":
            up()
        elif args.command == "status":
            status()
        elif args.command == "smoke-test":
            smoke_test()
        elif args.command == "verify":
            verify(args.full)
        elif args.command == "down":
            down(force=args.force)
        return 0
    except DemoError as exc:
        print(f"ERROR  {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
