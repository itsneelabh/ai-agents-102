from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from opentelemetry import propagate
from opentelemetry.trace import SpanKind, Status, StatusCode

from .telemetry import Telemetry


NAMESPACE = os.environ.get("MCP_OPS_NAMESPACE", "mcp-stateless-demo")
KUBERNETES_URL = os.environ.get(
    "KUBERNETES_SERVICE_URL", "https://kubernetes.default.svc"
).rstrip("/")
SERVICE_ACCOUNT_DIR = Path("/var/run/secrets/kubernetes.io/serviceaccount")


async def list_workloads(telemetry: Telemetry) -> dict[str, Any]:
    """List Deployments and their desired, ready, and available replica state."""
    body = await _kubernetes_get(
        telemetry,
        f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments",
        "deployments",
    )
    workloads = []
    for item in body.get("items", []):
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        desired = int(spec.get("replicas") or 0)
        ready = int(status.get("readyReplicas") or 0)
        containers = ((spec.get("template") or {}).get("spec") or {}).get("containers") or []
        workloads.append(
            {
                "name": metadata.get("name", ""),
                "desired_replicas": desired,
                "ready_replicas": ready,
                "available_replicas": int(status.get("availableReplicas") or 0),
                "healthy": desired == ready,
                "images": [container.get("image", "") for container in containers],
            }
        )
    return {"namespace": NAMESPACE, "workloads": workloads}


async def get_pod_status(telemetry: Telemetry, label_selector: str = "") -> dict[str, Any]:
    """Get Pod phase, readiness, and restart counts, optionally filtered by label."""
    path = f"/api/v1/namespaces/{NAMESPACE}/pods"
    if label_selector:
        path = f"{path}?labelSelector={quote(label_selector, safe='=,')}"
    body = await _kubernetes_get(telemetry, path, "pods")
    pods = []
    for item in body.get("items", []):
        metadata = item.get("metadata") or {}
        spec = item.get("spec") or {}
        status = item.get("status") or {}
        containers = [
            {
                "name": container.get("name", ""),
                "ready": bool(container.get("ready")),
                "restart_count": int(container.get("restartCount") or 0),
                "image": container.get("image", ""),
            }
            for container in status.get("containerStatuses") or []
        ]
        pods.append(
            {
                "name": metadata.get("name", ""),
                "phase": status.get("phase", "Unknown"),
                "node": spec.get("nodeName", ""),
                "ready": bool(containers) and all(container["ready"] for container in containers),
                "total_restarts": sum(container["restart_count"] for container in containers),
                "containers": containers,
            }
        )
    return {"namespace": NAMESPACE, "label_selector": label_selector, "pods": pods}


async def _kubernetes_get(telemetry: Telemetry, path: str, resource: str) -> dict[str, Any]:
    with telemetry.tracer.start_as_current_span(
        f"HTTP GET kubernetes {resource}",
        kind=SpanKind.CLIENT,
        attributes={
            "http.request.method": "GET",
            "server.address": "kubernetes.default.svc",
            "url.path": path.split("?", 1)[0],
            "k8s.namespace.name": NAMESPACE,
            "k8s.resource.type": resource,
        },
    ) as span:
        url_path = path.split("?", 1)[0]
        telemetry.logger.info(
            "Kubernetes API request",
            extra={
                "http_request_method": "GET",
                "url_path": url_path,
                "k8s_resource_type": resource,
                "k8s_namespace_name": NAMESPACE,
            },
        )
        headers = _kubernetes_headers()
        propagate.inject(headers)
        async with httpx.AsyncClient(timeout=10, verify=_kubernetes_verify()) as client:
            response = await client.get(f"{KUBERNETES_URL}{path}", headers=headers)
        span.set_attribute("http.response.status_code", response.status_code)
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            span.record_exception(exc)
            span.set_status(Status(StatusCode.ERROR, str(exc)))
            telemetry.logger.warning(
                "Kubernetes API request failed",
                extra={
                    "url_path": url_path,
                    "k8s_resource_type": resource,
                    "http_status_code": response.status_code,
                },
            )
            raise
        body = json.loads(response.text)
        telemetry.logger.info(
            "Kubernetes API response",
            extra={
                "url_path": url_path,
                "k8s_resource_type": resource,
                "http_status_code": response.status_code,
                "item_count": len(body.get("items", [])),
            },
        )
        return body


def _kubernetes_headers() -> dict[str, str]:
    token_path = SERVICE_ACCOUNT_DIR / "token"
    if not token_path.exists():
        raise RuntimeError("Kubernetes ServiceAccount token is unavailable")
    return {"authorization": f"Bearer {token_path.read_text(encoding='utf-8').strip()}"}


def _kubernetes_verify() -> str | bool:
    ca_path = SERVICE_ACCOUNT_DIR / "ca.crt"
    return str(ca_path) if ca_path.exists() else True
