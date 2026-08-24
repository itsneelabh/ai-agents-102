from __future__ import annotations

import argparse
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException


SERVICES: dict[str, dict[str, Any]] = {
    "orders": {
        "service_name": "orders",
        "owner": "Commerce Platform",
        "version": "2.7.1",
        "status": "healthy",
        "description": "Accepts and tracks customer orders.",
    },
    "payments": {
        "service_name": "payments",
        "owner": "Financial Systems",
        "version": "4.3.0",
        "status": "healthy",
        "description": "Authorizes payments and records settlement state.",
    },
    "shipping": {
        "service_name": "shipping",
        "owner": "Fulfillment",
        "version": "1.12.4",
        "status": "degraded",
        "description": "Calculates shipment options and delivery estimates.",
    },
}

app = FastAPI(
    title="Local Tool Demo - Service Details API",
    version="1.0.0",
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ready"}


@app.get("/services/{service_name}")
def service_details(service_name: str) -> dict[str, Any]:
    service = SERVICES.get(service_name)
    if service is None:
        raise HTTPException(status_code=404, detail=f"unknown service: {service_name}")
    return service


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local service-details REST API.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
