from __future__ import annotations

import argparse
import json
from functools import partial
from typing import Any

import httpx

from harness import AgentHarness, OllamaClient, print_section_header
from tool_contract import RegisteredTool, ToolRegistry
from tools import (
    CURRENT_TIME_DEFINITION,
    SERVICE_DETAILS_DEFINITION,
    get_current_time,
    get_service_details,
)


DEFAULT_QUESTION = (
    "What is the current time in America/Chicago, and what are the ownership, "
    "version, and health details for the payments service?"
)


def build_registry(service_api_url: str) -> ToolRegistry:
    registry = ToolRegistry()

    # PRESENTATION PAGE 2 - STEP 3: BIND
    # Join each model-facing definition to the code or adapter that will run.
    time_tool = RegisteredTool(
        definition=CURRENT_TIME_DEFINITION,
        executor=get_current_time,
        execution_kind="local command",
        target="date +%Y-%m-%d %H:%M:%S %Z",
    )
    service_tool = RegisteredTool(
        definition=SERVICE_DETAILS_DEFINITION,
        executor=partial(get_service_details, base_url=service_api_url),
        execution_kind="REST API",
        target=f"GET {service_api_url.rstrip('/')}/services/{{service_name}}",
    )

    # PRESENTATION PAGE 2 - STEP 4: REGISTER
    # Store the completed bindings so the harness can discover them by name.
    registry.register(time_tool)
    registry.register(service_tool)
    return registry


def verify_service_api(base_url: str) -> None:
    response = httpx.get(f"{base_url.rstrip('/')}/health", timeout=5)
    response.raise_for_status()
    if response.json().get("status") != "ready":
        raise RuntimeError("service-details API is not ready")


def show_registrations(registry: ToolRegistry) -> None:
    print_section_header("REGISTERED TOOLS")
    for tool in registry.registered_tools():
        model_view = tool.definition.as_ollama_tool()
        executor = tool.executor
        if isinstance(executor, partial):
            executor_name = getattr(executor.func, "__name__", type(executor.func).__name__)
        else:
            executor_name = getattr(executor, "__name__", type(executor).__name__)
        harness_view: dict[str, Any] = {
            "executor": executor_name,
            "execution_kind": tool.execution_kind,
            "target": tool.target,
        }
        print(
            json.dumps(
                {
                    "model_sees": model_view,
                    "harness_keeps": harness_view,
                },
                indent=2,
            )
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Demonstrate explicit AI tool definition, registration, and invocation."
    )
    parser.add_argument("question", nargs="?", default=DEFAULT_QUESTION)
    parser.add_argument("--model", default="gemma4:12b")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    parser.add_argument("--service-api-url", default="http://127.0.0.1:8091")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    registry = build_registry(args.service_api_url)
    show_registrations(registry)

    verify_service_api(args.service_api_url)
    ollama = OllamaClient(base_url=args.ollama_url, model=args.model)
    ollama.verify_model()

    harness = AgentHarness(registry=registry, ollama=ollama)
    harness.run(args.question)


if __name__ == "__main__":
    main()
