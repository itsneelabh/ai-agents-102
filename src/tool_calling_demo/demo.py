from __future__ import annotations

from pathlib import Path

from .agent import AgentResult, ReActAgent
from .llm import MockLLMClient, OllamaLLMClient
from .services import JsonService, start_mock_llm, start_ollama_proxy, start_shipping_api
from .telemetry import TelemetrySink, Tracer, export_all
from .tools import MCPClient, ToolRegistry, catalog_lookup_tool, mcp_policy_tool, shipping_quote_tool


DEFAULT_QUESTION = "Can we ship demo-laptop-13 to Austin, TX for an enterprise customer?"
DEFAULT_OLLAMA_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "gemma4:12b"


def run_demo(
    out_dir: str | Path = "telemetry/latest",
    question: str = DEFAULT_QUESTION,
    *,
    llm_provider: str = "mock",
    ollama_base_url: str = DEFAULT_OLLAMA_BASE_URL,
    ollama_model: str = DEFAULT_OLLAMA_MODEL,
    ollama_timeout_seconds: float = 120,
) -> tuple[AgentResult, dict[str, Path]]:
    sink = TelemetrySink(out_dir)
    sink.reset()
    agent_tracer = Tracer("react-agent", sink)
    llm_service: JsonService | None = None
    api_service = start_shipping_api(sink)
    mcp_client: MCPClient | None = None
    try:
        if llm_provider == "mock":
            llm_service = start_mock_llm(sink)
            llm_client = MockLLMClient(llm_service.base_url, agent_tracer)
        elif llm_provider == "ollama":
            llm_service = start_ollama_proxy(sink, ollama_base_url, ollama_timeout_seconds)
            llm_client = OllamaLLMClient(llm_service.base_url, ollama_model, agent_tracer, timeout_seconds=ollama_timeout_seconds)
        else:
            raise ValueError(f"unknown llm_provider: {llm_provider}")
        mcp_client = MCPClient(sink, agent_tracer)
        registry = ToolRegistry(
            [
                catalog_lookup_tool(agent_tracer),
                shipping_quote_tool(api_service.base_url, agent_tracer),
                mcp_policy_tool(mcp_client, agent_tracer),
            ]
        )
        agent = ReActAgent(
            name="tool-calling-demo-agent",
            llm=llm_client,
            tools=registry,
            tracer=agent_tracer,
        )
        result = agent.run(question)
    finally:
        if mcp_client is not None:
            mcp_client.close()
        if llm_service is not None:
            llm_service.close()
        api_service.close()
    paths = export_all(sink)
    return result, paths
