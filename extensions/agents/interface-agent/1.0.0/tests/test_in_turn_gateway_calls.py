"""The runtime's own API reads go through the gateway.

The asset read and the background-removal model call use the turn's MCP
client and the medialake-api tools, bound to the run; the UI-action list
comes from the C2 context's uiActions. No call is SigV4-signed as a service.
"""

from __future__ import annotations

import json

import pytest

import server
import tools


class Client:
    def __init__(self, answer, status="success"):
        self.answer, self.status, self.calls = answer, status, []

    def call_tool_sync(self, tool_use_id, name, arguments):
        self.calls.append((name, arguments))
        return {
            "status": self.status,
            "toolUseId": tool_use_id,
            "content": [{"text": json.dumps(self.answer)}],
        }


def test_call_gateway_tool_uses_the_turns_client():
    client = Client({"data": {"id": "asset-1"}})
    token = tools.set_gateway_client(client)
    try:
        assert tools.call_gateway_tool("get_asset", {"asset_id": "asset-1"}) == {
            "data": {"id": "asset-1"}
        }
    finally:
        tools._GATEWAY_CLIENT.reset(token)
    assert client.calls == [("medialake-api___get_asset", {"asset_id": "asset-1"})]
    with pytest.raises(tools.GatewayToolError):
        tools.call_gateway_tool("get_asset", {})  # no client in this context


def test_an_error_result_raises():
    token = tools.set_gateway_client(Client({}, status="error"))
    try:
        with pytest.raises(tools.GatewayToolError):
            tools.call_gateway_tool("invoke_model", {})
    finally:
        tools._GATEWAY_CLIENT.reset(token)


def test_the_asset_tree_comes_through_get_asset():
    client = Client({"data": {"id": "asset-1", "representations": []}})
    token = tools.set_gateway_client(client)
    try:
        assert server._fetch_asset_tree("asset-1", "t-1") == {
            "id": "asset-1",
            "representations": [],
        }
    finally:
        tools._GATEWAY_CLIENT.reset(token)
    assert server._fetch_asset_tree("asset-1", "t-1") is None  # no client: nothing read


def test_ui_actions_come_from_the_context():
    actions = [
        {
            "type": "navigate",
            "plane": "ui",
            "label": "Go",
            "description": "Open a page",
            "gate": "auto",
        }
    ]
    text = server._action_prompt_from_context({"uiActions": actions})
    assert "navigate" in text and "applies automatically" in text
    assert server._action_prompt_from_context({}) == ""
