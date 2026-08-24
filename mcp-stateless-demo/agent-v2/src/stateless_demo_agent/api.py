from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import httpx2
from demo_common.telemetry import configure_telemetry
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .runtime import DEFAULT_QUESTION, Mode, Protocol, ProtocolHarness, RunManager


telemetry = configure_telemetry("mcp-protocol-agent")
harness = ProtocolHarness(telemetry)
manager = RunManager(harness)
STATIC_DIR = Path(os.environ.get("STATIC_DIR", "/app/ui"))


@asynccontextmanager
async def lifespan(_: Starlette):
    await manager.start()
    telemetry.logger.info("MCP protocol comparison agent started")
    yield
    await manager.stop()


async def index(_: Request) -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


async def live(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


async def ready(_: Request) -> JSONResponse:
    is_ready = manager.worker_task is not None
    return JSONResponse(
        {"status": "ready" if is_ready else "starting"},
        status_code=200 if is_ready else 503,
    )


async def protocols(_: Request) -> JSONResponse:
    return JSONResponse(
        {
            "release_status": "Final MCP 2026-07-28 protocol with stable Python SDK 2.0.0",
            "sdk": {"client": "mcp-python 2.0.0", "legacy_server": "mcp-python 1.27.2", "stateless_server": "mcp-python 2.0.0"},
            "protocols": {
                "legacy": {
                    "label": "2025 Handshake",
                    "version": "2025-11-25",
                    "bootstrap": "initialize + notifications/initialized",
                    "session": "Mcp-Session-Id present",
                    "routing": "Session must return to the owning replica",
                },
                "stateless": {
                    "label": "2026 Stateless",
                    "version": "2026-07-28",
                    "bootstrap": "server/discover",
                    "session": "No Mcp-Session-Id",
                    "routing": "Any compatible replica can handle each request",
                },
            },
        }
    )


async def tools(request: Request) -> JSONResponse:
    protocol = _protocol(request.query_params.get("protocol", "stateless"))
    return JSONResponse(
        {
            "protocol": protocol,
            "source": harness.endpoint(protocol),
            "discovered_at": harness.discovered_at[protocol],
            "tools": harness.tool_schemas(protocol),
        }
    )


async def refresh_tools(request: Request) -> JSONResponse:
    body = await _json_body(request)
    try:
        protocol = _protocol(body.get("protocol", "stateless"))
        discovered = await harness.refresh_tools(protocol)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except Exception as exc:
        telemetry.logger.exception(
            "Tool catalog refresh failed",
            extra={"protocol_path": str(body.get("protocol", "stateless"))},
        )
        return JSONResponse({"detail": f"MCP discovery failed: {exc}"}, status_code=502)
    return JSONResponse(
        {
            "protocol": protocol,
            "source": harness.endpoint(protocol),
            "discovered_at": harness.discovered_at[protocol],
            "tools": discovered,
        }
    )


async def create_run(request: Request) -> JSONResponse:
    body = await _json_body(request)
    question = str(body.get("question") or DEFAULT_QUESTION).strip()
    if len(question) < 3 or len(question) > 1200:
        return JSONResponse({"detail": "question must contain 3 to 1200 characters"}, status_code=400)
    try:
        protocol = _protocol(body.get("protocol", "stateless"))
        mode = _mode(body.get("mode", "mock"))
        record = await manager.create(question, mode, protocol)
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=400)
    except asyncio.QueueFull:
        return JSONResponse({"detail": "run queue is full"}, status_code=429)

    base = str(request.base_url).rstrip("/")
    response = record.as_dict(manager.jaeger_base_url)
    response.update(
        {
            "status_url": f"{base}/api/runs/{record.run_id}",
            "events_url": f"{base}/api/runs/{record.run_id}/events",
        }
    )
    return JSONResponse(response, status_code=202)


async def get_run(request: Request) -> JSONResponse:
    record = manager.get(request.path_params["run_id"])
    if record is None:
        return JSONResponse({"detail": "run not found"}, status_code=404)
    return JSONResponse(record.as_dict(manager.jaeger_base_url))


async def run_events(request: Request) -> JSONResponse | StreamingResponse:
    record = manager.get(request.path_params["run_id"])
    if record is None:
        return JSONResponse({"detail": "run not found"}, status_code=404)
    try:
        after_id = int(request.headers.get("last-event-id", "0"))
    except ValueError:
        return JSONResponse({"detail": "Last-Event-ID must be an integer"}, status_code=400)

    async def stream() -> AsyncIterator[str]:
        async for event in manager.events(record, after_id):
            if event is None:
                yield ": keepalive\n\n"
                continue
            data = json.dumps(event.as_dict(), separators=(",", ":"), default=str)
            yield f"id: {event.id}\nevent: {event.type}\ndata: {data}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


async def system(_: Request) -> JSONResponse:
    urls = {
        "legacy": os.environ.get(
            "MCP_LEGACY_HEALTH_URL",
            "http://ops-mcp-legacy.mcp-stateless-demo.svc.cluster.local:8080/health/ready",
        ),
        "stateless": os.environ.get(
            "MCP_STATELESS_HEALTH_URL",
            "http://ops-mcp-stateless.mcp-stateless-demo.svc.cluster.local:8080/health/ready",
        ),
        "collector": os.environ.get(
            "COLLECTOR_HEALTH_URL", "http://otel-collector.agent-demo.svc.cluster.local:13133/"
        ),
        "jaeger": os.environ.get(
            "JAEGER_QUERY_URL", "http://jaeger.travel-demo.svc.cluster.local:16686/api/services"
        ),
    }
    checks = list(await asyncio.gather(*(_check(name, url) for name, url in urls.items())))
    checks.append(
        await _check_ollama(f"{harness.ollama_url}/api/tags", harness.ollama_model)
    )
    return JSONResponse(
        {
            "service": "mcp-protocol-agent",
            "model": harness.ollama_model,
            "checks": {name: state for name, state in checks},
            "endpoints": {"legacy": harness.legacy_url, "stateless": harness.stateless_url},
        }
    )


async def _check(name: str, url: str) -> tuple[str, str]:
    try:
        async with httpx2.AsyncClient(timeout=2) as client:
            response = await client.get(url)
        return name, "up" if response.is_success else "down"
    except Exception:
        return name, "down"


async def _check_ollama(url: str, required_model: str) -> tuple[str, str]:
    try:
        async with httpx2.AsyncClient(timeout=2) as client:
            response = await client.get(url)
        response.raise_for_status()
        body = response.json()
        models = body.get("models", []) if isinstance(body, dict) else []
        available = {
            str(model.get("name") or model.get("model") or "")
            for model in models
            if isinstance(model, dict)
        }
        return "ollama", "up" if required_model in available else "model-missing"
    except Exception:
        return "ollama", "down"


async def _json_body(request: Request) -> dict[str, object]:
    try:
        value = await request.json()
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _protocol(value: object) -> Protocol:
    if value not in {"legacy", "stateless"}:
        raise ValueError("protocol must be 'legacy' or 'stateless'")
    return value  # type: ignore[return-value]


def _mode(value: object) -> Mode:
    if value not in {"mock", "ollama"}:
        raise ValueError("mode must be 'mock' or 'ollama'")
    return value  # type: ignore[return-value]


app = Starlette(
    debug=False,
    lifespan=lifespan,
    routes=[
        Route("/", index),
        Route("/health/live", live),
        Route("/health/ready", ready),
        Route("/api/protocols", protocols),
        Route("/api/tools", tools),
        Route("/api/discovery/refresh", refresh_tools, methods=["POST"]),
        Route("/api/runs", create_run, methods=["POST"]),
        Route("/api/runs/{run_id}", get_run),
        Route("/api/runs/{run_id}/events", run_events),
        Route("/api/system", system),
        Mount("/static", app=StaticFiles(directory=STATIC_DIR), name="static"),
    ],
)
