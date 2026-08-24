from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .demo import DEFAULT_OLLAMA_BASE_URL, DEFAULT_OLLAMA_MODEL, DEFAULT_QUESTION, run_demo
from .preflight import DEFAULT_MODEL, DEFAULT_POD_OLLAMA_URL, DEFAULT_PROBE_WORKLOAD, format_report, preflight_from_environment


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the AI agent tool-calling observability demo.")
    sub = parser.add_subparsers(dest="command")
    run = sub.add_parser("run", help="run the demo and export telemetry")
    run.add_argument(
        "--out",
        default=os.environ.get("TOOL_DEMO_TELEMETRY_OUT", "telemetry/latest"),
        help="output directory for telemetry files",
    )
    run.add_argument("--question", default=DEFAULT_QUESTION, help="user question for the agent")
    run.add_argument(
        "--llm",
        choices=["mock", "ollama"],
        default=os.environ.get("TOOL_DEMO_LLM_PROVIDER", "mock"),
        help="LLM provider to use. Use 'ollama' for a locally hosted Ollama model.",
    )
    run.add_argument(
        "--model",
        default=os.environ.get("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        help="Ollama model name when --llm ollama is used.",
    )
    run.add_argument(
        "--ollama-url",
        default=os.environ.get("OLLAMA_BASE_URL", DEFAULT_OLLAMA_BASE_URL),
        help="Base URL for the local Ollama server.",
    )
    run.add_argument(
        "--ollama-timeout",
        type=float,
        default=float(os.environ.get("OLLAMA_TIMEOUT_SECONDS", "120")),
        help="Timeout in seconds for Ollama requests.",
    )
    preflight = sub.add_parser("preflight", help="validate the supported kind cluster and optional live Ollama path")
    preflight.add_argument("--live", action="store_true", help="also verify Ollama, the required model, and a real tool call")
    preflight.add_argument("--json", action="store_true", dest="json_output", help="emit the structured preflight report as JSON")
    preflight.add_argument(
        "--model",
        default=os.environ.get("OLLAMA_MODEL", DEFAULT_MODEL),
        help="required Ollama model for live mode",
    )
    preflight.add_argument(
        "--pod-ollama-url",
        default=os.environ.get("TOOL_DEMO_POD_OLLAMA_URL", DEFAULT_POD_OLLAMA_URL),
        help="Ollama URL as reached from the Kubernetes Pod network",
    )
    preflight.add_argument(
        "--probe-workload",
        default=os.environ.get("TOOL_DEMO_PREFLIGHT_PROBE_WORKLOAD", DEFAULT_PROBE_WORKLOAD),
        help="existing namespace travel-demo workload used for the non-mutating Pod-network probe",
    )
    preflight.add_argument("--command-timeout", type=float, default=10, help="kubectl command timeout in seconds")
    preflight.add_argument("--ollama-timeout", type=float, default=240, help="live Ollama request timeout in seconds")
    serve = sub.add_parser("serve", help="run the live agent API and console")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    shipping = sub.add_parser("serve-shipping", help="run the separate shipping API")
    shipping.add_argument("--host", default="0.0.0.0")
    shipping.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    mcp_ops_agent = sub.add_parser("serve-mcp-ops-agent", help="run the Kubernetes Operations MCP agent and console")
    mcp_ops_agent.add_argument("--host", default="0.0.0.0")
    mcp_ops_agent.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    mcp_ops_server = sub.add_parser("serve-mcp-ops-server", help="run the read-only Kubernetes Operations MCP server")
    mcp_ops_server.add_argument("--host", default="0.0.0.0")
    mcp_ops_server.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    args = parser.parse_args(argv)

    if args.command == "preflight":
        report = preflight_from_environment(
            model=args.model,
            pod_ollama_url=args.pod_ollama_url,
            probe_workload=args.probe_workload,
            command_timeout=args.command_timeout,
            ollama_timeout=args.ollama_timeout,
        ).run(live=args.live)
        if args.json_output:
            print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        else:
            print(format_report(report))
        return 0 if report.ok else 1

    if args.command in {"serve", "serve-shipping", "serve-mcp-ops-agent", "serve-mcp-ops-server"}:
        import uvicorn

        targets = {
            "serve": "tool_calling_demo.live_api:app",
            "serve-shipping": "tool_calling_demo.shipping_api:app",
            "serve-mcp-ops-agent": "tool_calling_demo.mcp_ops_api:app",
            "serve-mcp-ops-server": "tool_calling_demo.mcp_ops_server:app",
        }
        target = targets[args.command]
        uvicorn.run(target, host=args.host, port=args.port, access_log=False)
        return 0

    if args.command in (None, "run"):
        exit_code = 0
        result, paths = run_demo(
            Path(args.out),
            args.question,
            llm_provider=args.llm,
            ollama_base_url=args.ollama_url,
            ollama_model=args.model,
            ollama_timeout_seconds=args.ollama_timeout,
        )
        print("Final answer:")
        print(result.answer)
        print()
        print(f"LLM provider: {args.llm}")
        if args.llm == "ollama":
            print(f"Ollama model: {args.model}")
            print(f"Ollama URL: {args.ollama_url}")
        print(f"Iterations: {result.iterations}")
        print(f"Tool calls: {result.tool_calls}")
        print()
        print("Telemetry:")
        for label, path in paths.items():
            print(f"  {label}: {path}")
        if "otlp_export" in paths:
            print()
            print("OTLP export:")
            try:
                status = json.loads(paths["otlp_export"].read_text(encoding="utf-8"))
                print(f"  endpoint: {status.get('endpoint', '')}")
                print(f"  ok: {status.get('ok', False)}")
                if not status.get("ok", False):
                    exit_code = 1
                if "http_status" in status:
                    print(f"  http_status: {status['http_status']}")
                if status.get("error"):
                    print(f"  error: {status['error']}")
            except (OSError, json.JSONDecodeError) as exc:
                print(f"  status unavailable: {exc}")
                exit_code = 1
        return exit_code
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
