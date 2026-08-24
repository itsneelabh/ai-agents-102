from __future__ import annotations

import asyncio

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field
from opentelemetry import propagate
from opentelemetry.trace import SpanKind

from .live_telemetry import configure_telemetry


telemetry = configure_telemetry("shipping-api")
quote_counter = telemetry.meter.create_counter("shipping.quotes")
app = FastAPI(title="Demo Shipping API", version="0.2.0", docs_url="/api/docs")


class ShippingQuoteRequest(BaseModel):
    sku: str = Field(min_length=1, max_length=100)
    destination: str = Field(min_length=2, max_length=200)


@app.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/shipping/quote")
async def quote(payload: ShippingQuoteRequest, request: Request) -> dict[str, object]:
    parent = propagate.extract(dict(request.headers))
    with telemetry.tracer.start_as_current_span(
        "POST /v1/shipping/quote",
        context=parent,
        kind=SpanKind.SERVER,
        attributes={
            "http.request.method": "POST",
            "url.path": "/v1/shipping/quote",
            "api.name": "shipping",
            "api.operation": "quote",
            "shipping.destination": payload.destination,
        },
    ) as span:
        await asyncio.sleep(0.55)
        result = {
            "sku": payload.sku,
            "destination": payload.destination,
            "carrier": "BlueLine Ground",
            "eta_days": 3,
            "price_usd": 18.75,
            "api_correlation_id": "ship-demo-42",
        }
        span.set_attribute("http.response.status_code", 200)
        span.set_attribute("shipping.carrier", result["carrier"])
        quote_counter.add(1, {"carrier": result["carrier"]})
        telemetry.logger.info(
            "shipping quote created",
            extra={
                "sku": payload.sku,
                "destination": payload.destination,
                "api_correlation_id": result["api_correlation_id"],
            },
        )
        return result
