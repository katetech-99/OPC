import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from my_team.run_team import load_stitch_mcp_config
from openhands.sdk.mcp import create_mcp_tools
from openhands.sdk.mcp.definition import MCPToolObservation


OFFICIAL_STITCH_TOOLS = {
    "create_project",
    "get_project",
    "list_projects",
    "list_screens",
    "get_screen",
    "generate_screen_from_text",
    "edit_screens",
    "generate_variants",
    "create_design_system",
    "update_design_system",
    "list_design_systems",
    "apply_design_system",
}


def _json_from_observation(observation: MCPToolObservation) -> Any:
    start = observation.text.find("{")
    assert start >= 0
    return json.loads(observation.text[start:])


def _call_stitch_tool(tool, arguments: dict[str, str]) -> Any:
    assert tool.executor is not None
    action = tool.action_from_arguments(arguments)
    observation = tool.executor(action)
    assert isinstance(observation, MCPToolObservation)
    assert observation.is_error is False
    return _json_from_observation(observation)


def test_stitch_sdk_package_exports_expected_tools():
    result = subprocess.run(
        [
            "node",
            "-e",
            (
                "import('@google/stitch-sdk').then(m => "
                "console.log(JSON.stringify(m.toolDefinitions.map(t => t.name))))"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    tool_names = set(json.loads(result.stdout))

    assert OFFICIAL_STITCH_TOOLS <= tool_names


def test_stitch_mcp_auto_config_uses_official_proxy(monkeypatch):
    monkeypatch.delenv("MY_TEAM_STITCH_MCP_CONFIG", raising=False)
    monkeypatch.delenv("STITCH_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    monkeypatch.delenv("STITCH_HOST", raising=False)
    monkeypatch.delenv("STITCH_API_URL", raising=False)
    monkeypatch.delenv("STITCH_API_ENDPOINT", raising=False)
    monkeypatch.setenv("STITCH_API_KEY", "unit-test-key")

    config = load_stitch_mcp_config()

    servers = config["mcpServers"]
    assert isinstance(servers, dict)
    server = servers["stitch"]
    assert isinstance(server, dict)
    assert server["command"] == "node"
    assert Path(server["args"][0]).name == "stitch_mcp_proxy.mjs"
    env = server["env"]
    assert isinstance(env, dict)
    assert env["STITCH_API_KEY"] == "unit-test-key"


def test_stitch_mcp_real_api_lists_projects():
    has_api_key = bool(os.environ.get("STITCH_API_KEY"))
    has_oauth = bool(
        os.environ.get("STITCH_ACCESS_TOKEN") and os.environ.get("GOOGLE_CLOUD_PROJECT")
    )
    if not (has_api_key or has_oauth):
        pytest.skip("STITCH_API_KEY or OAuth environment is required.")

    with create_mcp_tools(load_stitch_mcp_config(), timeout=30.0) as client:
        tools = {tool.name: tool for tool in client.tools}
        assert OFFICIAL_STITCH_TOOLS <= set(tools)
        result = _call_stitch_tool(tools["list_projects"], {"filter": "view=owned"})

    assert isinstance(result, dict)
