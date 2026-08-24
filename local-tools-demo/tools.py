from __future__ import annotations

import os
import subprocess
from typing import Any
from urllib.parse import quote

import httpx

from tool_contract import ToolDefinition


# PRESENTATION PAGE 2 - STEP 2: DEFINE
# These are the model-facing names, descriptions, and argument schemas.
CURRENT_TIME_DEFINITION = ToolDefinition(
    name="get_current_time",
    description="Get the current date and time in a supported timezone.",
    input_schema={
        "type": "object",
        "properties": {
            "timezone": {
                "type": "string",
                "description": "Timezone used to format the local command output.",
                "enum": ["UTC", "America/Chicago", "America/New_York"],
            }
        },
        "required": ["timezone"],
        "additionalProperties": False,
    },
)


SERVICE_DETAILS_DEFINITION = ToolDefinition(
    name="get_service_details",
    description="Get ownership, version, and health details for an application service.",
    input_schema={
        "type": "object",
        "properties": {
            "service_name": {
                "type": "string",
                "description": "Application service to inspect.",
                "enum": ["orders", "payments", "shipping"],
            }
        },
        "required": ["service_name"],
        "additionalProperties": False,
    },
)


# PRESENTATION PAGE 2 - STEP 1: IMPLEMENT
# These are ordinary Python functions. They become agent tools only after the
# definitions above are bound and registered in demo.py.
def get_current_time(arguments: dict[str, Any]) -> dict[str, Any]:
    """Run one fixed local command after the harness validates the timezone."""

    timezone = arguments["timezone"]
    environment = os.environ.copy()
    environment["TZ"] = timezone

    completed = subprocess.run(
        ["date", "+%Y-%m-%d %H:%M:%S %Z"],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    return {
        "timezone": timezone,
        "current_time": completed.stdout.strip(),
        "source": "local date command",
    }


def get_service_details(
    arguments: dict[str, Any],
    *,
    base_url: str,
) -> dict[str, Any]:
    """Translate tool arguments into a REST request owned by this adapter."""

    service_name = arguments["service_name"]
    encoded_name = quote(service_name, safe="")
    url = f"{base_url.rstrip('/')}/services/{encoded_name}"

    response = httpx.get(url, timeout=5)
    response.raise_for_status()
    result = response.json()
    if not isinstance(result, dict):
        raise ValueError("service-details API returned a non-object response")
    return result
