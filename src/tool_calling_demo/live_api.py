from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Literal

import httpx
from fastapi import FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .live_runtime import DEFAULT_QUESTION, RunManager, ToolCallingHarness
from .live_telemetry import configure_telemetry


telemetry = configure_telemetry("tool-calling-agent")
harness = ToolCallingHarness(telemetry)
manager = RunManager(harness)
STATIC_DIR = Path(__file__).with_name("static")


class CreateRunRequest(BaseModel):
    question: str = Field(default=DEFAULT_QUESTION, min_length=3, max_length=1000)
    mode: Literal["mock", "ollama"] = "mock"


@asynccontextmanager
async def lifespan(_: FastAPI):
    await manager.start()
    yield
    await manager.stop()


app = FastAPI(
    title="Agent Tool Calling Lab",
    version="0.2.0",
    lifespan=lifespan,
    docs_url="/api/docs",
    openapi_url="/api/openapi.json",
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/health/ready")
async def ready() -> dict[str, str]:
    return {"status": "ready" if manager.worker_task is not None else "starting"}


@app.get("/api/tools")
async def tools() -> dict[str, object]:
    return {"tools": harness.tool_schemas()}


@app.post("/api/runs", status_code=status.HTTP_202_ACCEPTED)
async def create_run(payload: CreateRunRequest, request: Request) -> JSONResponse:
    try:
        record = await manager.create(payload.question.strip(), payload.mode)
    except asyncio.QueueFull as exc:
        raise HTTPException(status_code=429, detail="run queue is full") from exc
    base = str(request.base_url).rstrip("/")
    body = record.as_dict(manager.jaeger_base_url)
    body.update(
        {
            "status_url": f"{base}/api/runs/{record.run_id}",
            "events_url": f"{base}/api/runs/{record.run_id}/events",
        }
    )
    return JSONResponse(body, status_code=status.HTTP_202_ACCEPTED)


@app.get("/api/runs/{run_id}")
async def get_run(run_id: str) -> dict[str, object]:
    record = manager.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="run not found")
    return record.as_dict(manager.jaeger_base_url)


@app.get("/api/runs/{run_id}/events")
async def run_events(
    run_id: str,
    last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
) -> StreamingResponse:
    record = manager.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="run not found")
    try:
        after_id = int(last_event_id or 0)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Last-Event-ID must be an integer") from exc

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


@app.get("/api/system")
async def system_status() -> dict[str, object]:
    checks = await asyncio.gather(
        _check("shipping", f"{harness.shipping_url}/health/live"),
        _check("collector", os.environ.get("COLLECTOR_HEALTH_URL", "http://otel-collector:13133/")),
        _check("jaeger", os.environ.get("JAEGER_QUERY_URL", "http://jaeger.travel-demo.svc.cluster.local:16686/api/services")),
        _check("ollama", f"{harness.ollama_url}/api/tags"),
    )
    return {
        "service": "tool-calling-agent",
        "model": harness.ollama_model,
        "checks": {name: state for name, state in checks},
    }


async def _check(name: str, url: str) -> tuple[str, str]:
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            response = await client.get(url)
        return name, "up" if response.is_success else "down"
    except httpx.HTTPError:
        return name, "down"
