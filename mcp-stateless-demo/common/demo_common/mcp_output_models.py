"""Typed MCP output contracts shared by both protocol-comparison servers.

The Kubernetes adapter in ``operations`` intentionally returns ordinary dictionaries.
These models sit at each MCP server boundary: the SDK turns their annotations into
``outputSchema`` entries during ``tools/list`` and serializes validated model
instances into ``structuredContent`` during ``tools/call``.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class MCPOutputModel(BaseModel):
    """Reject undeclared fields so the advertised contract stays trustworthy."""

    model_config = ConfigDict(extra="forbid")


class Workload(MCPOutputModel):
    """Replica and image state for one Kubernetes Deployment."""

    name: str = Field(description="Kubernetes Deployment name.")
    desired_replicas: int = Field(description="Replica count requested by the Deployment spec.")
    ready_replicas: int = Field(description="Replica count currently reporting ready.")
    available_replicas: int = Field(description="Replica count currently available.")
    healthy: bool = Field(description="Whether every desired replica is ready.")
    images: list[str] = Field(description="Container images declared by the Deployment.")


class ListWorkloadsResult(MCPOutputModel):
    """Structured result returned by the ``list_workloads`` MCP tool."""

    namespace: str = Field(description="Kubernetes namespace that was inspected.")
    workloads: list[Workload] = Field(description="Deployments visible to the MCP server.")


class ContainerStatus(MCPOutputModel):
    """Readiness and restart state for one container in a Pod."""

    name: str = Field(description="Container name.")
    ready: bool = Field(description="Whether Kubernetes currently reports the container ready.")
    restart_count: int = Field(description="Number of times the container has restarted.")
    image: str = Field(description="Container image reported by Kubernetes.")


class PodStatus(MCPOutputModel):
    """Operational state for one Kubernetes Pod."""

    name: str = Field(description="Kubernetes Pod name.")
    phase: str = Field(description="Current Kubernetes Pod phase.")
    node: str = Field(description="Node on which the Pod is scheduled, if assigned.")
    ready: bool = Field(description="Whether every reported container is ready.")
    total_restarts: int = Field(description="Combined restart count across all containers.")
    containers: list[ContainerStatus] = Field(description="Per-container readiness and restart details.")


class GetPodStatusResult(MCPOutputModel):
    """Structured result returned by the ``get_pod_status`` MCP tool."""

    namespace: str = Field(description="Kubernetes namespace that was inspected.")
    label_selector: str = Field(description="Label selector applied to the Kubernetes Pod query.")
    pods: list[PodStatus] = Field(description="Pods matching the requested selector.")
